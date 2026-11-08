"""Bounded prerequisites for month-scale trajectories, via managed WSL.

The circle is an independent analytic display model, not a CDE2 integration or
browser measurement. Production reads validate the immutable install and Rail;
the future admission probe calls the real selector with a recording worker and
never creates a prediction process. Nothing changes the active configuration.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace


def digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def positive(value, name, *, zero=False):
    number = float(value)
    if isinstance(value, bool) or not math.isfinite(number) or number < 0 or (not zero and number == 0):
        raise ValueError(f"{name} must be finite and {'nonnegative' if zero else 'positive'}")
    return number


def circle_quality(radius, mu, horizon, samples, fractions, screen_radii, target):
    """Exact circle endpoints plus independent off-grid, same-time queries.

    Rotational symmetry makes one interval representative of every interval.
    The sagitta is a geometric maximum for arcs <= half a revolution. The
    same-time interpolation and local pick errors are sampled, not certified.
    """
    radius, mu, horizon = (positive(v, k) for v, k in
                           ((radius, "radius"), (mu, "mu"), (horizon, "horizon")))
    if isinstance(samples, bool) or int(samples) != samples or not 2 <= samples <= 8192:
        raise ValueError("samples must be an integer in [2, 8192]")
    fractions = [positive(f, "off-grid fraction") for f in fractions]
    if not fractions or any(f >= 1 for f in fractions):
        raise ValueError("queries must be strictly inside an output interval")
    screen_radii = [positive(v, "screen radius") for v in screen_radii]
    target = positive(target, "pixel target")
    period = 2*math.pi*math.sqrt(radius**3/mu)
    dt = horizon/(samples-1)
    angle = 2*math.pi*dt/period
    # Local coordinates relative to the first endpoint avoid subtracting R at
    # tiny angles. No display polyline is used as the reference trajectory.
    end = (-2*radius*math.sin(angle/2)**2, radius*math.sin(angle))
    length2 = sum(v*v for v in end)
    queries = []
    for fraction in fractions:
        theta = angle*fraction
        exact = (-2*radius*math.sin(theta/2)**2, radius*math.sin(theta))
        error = math.hypot(*(exact[j]-fraction*end[j] for j in range(2)))
        pick_fraction = min(1., max(0., sum(exact[j]*end[j] for j in range(2))/length2)) if length2 else None
        queries.append({"fraction": fraction, "same_time_error_m": error,
                        "local_pick_time_error_s": None if pick_fraction is None else abs(pick_fraction-fraction)*dt})
    unaliased = angle <= math.pi
    sagitta = 2*radius*math.sin(angle/4)**2 if unaliased else None
    views = []
    for screen_radius in screen_radii:
        # Restrict maximum segment angle to pi even for extremely loose targets.
        allowed_angle = 4*math.asin(math.sqrt(min(1., target/screen_radius)/2))
        required = math.ceil((2*math.pi*horizon/period)/allowed_angle)+1
        pixels = None if sagitta is None else sagitta*screen_radius/radius
        views.append({"orbit_radius_css_px": screen_radius, "geometric_error_css_px": pixels,
                      "geometric_target_met": pixels is not None and pixels <= target,
                      "uniform_samples_for_geometric_target": required,
                      "same_time_sampled_max_css_px": max(q["same_time_error_m"] for q in queries)*screen_radius/radius})
    return {"horizon_s": horizon, "samples": samples, "period_s": period,
            "dt_s": dt, "revolutions": horizon/period,
            "alias_risk": not unaliased, "geometric_max_m": sagitta,
            "queries": queries, "views": views,
            "initial_phase_time_branches": math.floor(horizon/period)+1,
            "branch_note": "same position recurs at distinct times; local pick error does not validate branch selection"}


def coverage(start, horizon, rail_start, rail_end, scene_end, wall, scale):
    start, horizon, rail_start, rail_end, scene_end, wall, scale = (
        positive(v, k, zero=k in {"start", "rail_start", "wall"}) for v, k in
        ((start, "start"), (horizon, "horizon"), (rail_start, "rail_start"),
         (rail_end, "rail_end"), (scene_end, "scene_end"), (wall, "wall"), (scale, "scale")))
    if rail_end <= rail_start:
        raise ValueError("Rail coverage must increase")
    end = start+horizon
    latest_end = end+wall*scale
    reasons = []
    if start < rail_start:
        reasons.append("before_rail_start")
    if latest_end > rail_end:
        reasons.append("insufficient_rail_coverage")
    if latest_end > scene_end:
        reasons.append("scenario_would_clip_horizon")
    return {"start_s": start, "horizon_s": horizon, "time_scale": scale,
            "first_requested_end_s": end, "latest_requested_end_s": latest_end,
            "observation_wall_s": wall, "last_eligible_start_s": min(rail_end, scene_end)-horizon-wall*scale,
            "satisfiable": not reasons, "reasons": reasons}


def admission_probe(body_ids, units, samples, horizon, budget, priority_ids):
    """Exercise installed ManeuverFuture.request admission, without physics."""
    from cde2.maneuvers.future import ManeuverFuture

    class Recorder:
        closed = False

        def submit(self, snapshot, request):
            self.snapshot, self.request = snapshot, request
            return SimpleNamespace()

    indices = {body: index for index, body in enumerate([*body_ids, "preflight_ship"])}
    if len(indices) != len(body_ids)+1 or any(body not in indices for body in priority_ids):
        raise ValueError("fixture identities must be unique and priorities present")
    snapshot = {"render_indices": indices, "body_indices": {"preflight_ship": len(body_ids)},
                "crafts": {"preflight_ship": {}}, "executions": {}, "replacements": {},
                "units": units, "time_s": 0}
    service = SimpleNamespace(snapshot=lambda: snapshot, context_revision=1, end_time=horizon)
    args = SimpleNamespace(position_scale=1., future_samples=samples, future_max_points=budget,
                           future_priority_indices=[indices[body] for body in priority_ids],
                           future_horizon=horizon, mode="tcp", future_wire_format="auto")
    future = ManeuverFuture()
    future.worker = recorder = Recorder()
    accepted = future.request(service, args)
    admitted = list(recorder.snapshot["render_indices"]) if accepted else []
    return {"accepted": accepted, "samples": samples, "budget_points": budget,
            "priority_ids": priority_ids, "catalog_count": len(indices), "admitted_ids": admitted,
            "omitted_ids": [body for body in indices if body not in admitted],
            "output_points_without_events": len(admitted)*samples,
            "events": 0, "probe": "installed admission only; no integration, encoding or drawing"}


def run(args):
    from orbital_p1 import verify_installation
    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    if profile.get("schema") != "cde2.long-horizon-preflight-profile.v1":
        raise ValueError("unsupported profile")
    # Validate all analytic inputs before touching the production inputs.
    quality = [{"orbit_id": orbit["id"], **circle_quality(
        orbit["radius_m"], orbit["mu_m3_s2"], horizon, profile["samples"],
        profile["off_grid_fractions"], profile["view"]["orbit_radius_css_px"],
        profile["view"]["error_target_css_px"])}
        for orbit in profile["orbits"] for horizon in profile["horizons_s"]]
    identity = verify_installation(args.installation)
    sys.path.insert(0, str(Path(identity["path"])/"python"))
    from cde2.streams.rail_table import RailTable
    from cde2.maneuvers.model import Units
    import cde2.maneuvers.future as future_module
    import cde2.streams.rail_table as rail_module
    for module in (future_module, rail_module):
        if not Path(module.__file__).resolve().is_relative_to(Path(identity["path"]).resolve()):
            raise ValueError("preflight imported an unverified product module")
    config_bytes = args.operator_config.read_bytes()
    operator = json.loads(config_bytes)
    if operator.get("schemaVersion") != 4:
        raise ValueError("expected Operator v4")
    streamer = operator["config"]["streamer"]
    if streamer["source"] != "rails":
        raise ValueError("this preflight requires the configured Rail source")
    configured_rail = Path(streamer["railsPath"])
    if configured_rail.is_absolute():
        expected_rail = configured_rail.resolve(strict=True)
    else:
        # Operator logical data/ paths are rooted in the caller's DataRoot.
        relative = configured_rail.relative_to("data")
        expected_rail = (args.data_root/relative).resolve(strict=True)
        if not expected_rail.is_relative_to(args.data_root.resolve(strict=True)):
            raise ValueError("configured Rail escapes DataRoot")
    if args.rail.resolve(strict=True) != expected_rail:
        raise ValueError("explicit Rail does not match Operator/DataRoot binding")
    with closing(RailTable(args.rail)) as table:
        descriptor = table.descriptor.to_dict()
        if table.interpolation != "hermite-v1":
            raise ValueError("register a separate workload for a non-Hermite Rail")
        physical = dict(profile["coverage"])
        physical["scene_end_s"] = positive(streamer["tEnd"], "scene end")
        checks = [coverage(physical["start_s"], horizon, table.start, table.end,
                           physical["scene_end_s"], physical["observation_wall_s"], scale)
                  for horizon in profile["horizons_s"] for scale in physical["time_scales"]]
        bodies = [body["body_id"] for body in table.bodies]
        if "earth" not in bodies:
            raise ValueError("register a reference body before using this profile")
        units = Units.from_metadata(table.header)
        configured_budget = int(streamer["future"]["maxPoints"])
        admission = [admission_probe(bodies, units, profile["samples"], 2592000, configured_budget,
                                     ["preflight_ship", "earth"])]
        # The current browser requests N per priority and two per other body,
        # subject to its existing floor/cap. Label that arithmetic as a model;
        # admission itself above/below executes the production Python selector.
        for priority in (["preflight_ship", "earth"], [*bodies, "preflight_ship"]):
            requested = profile["samples"]*len(priority)+2*(len(bodies)+1-len(priority))
            budget = min(500000, max(24000, requested))
            admission.append({"browser_budget_model": True, **admission_probe(
                bodies, units, profile["samples"], 2592000, budget, priority)})
    mixed = profile["mixed_horizon"]
    needed = math.ceil((mixed["short_samples"]-1)*mixed["long_horizon_s"]/mixed["short_horizon_s"]+1)
    effective = min(needed, profile["limits"]["request_samples"])
    dt = mixed["long_horizon_s"]/(effective-1)
    report = {"schema": "cde2.long-horizon-preflight.v1", "status": "prerequisites_recorded",
              "performance_measured": False, "production_display_quality_measured": False,
              "profile_sha256": digest(args.profile), "tool_sha256": digest(__file__),
              "installation": identity, "rail": {"path": str(args.rail.resolve()), **descriptor},
              "operator": {"path": str(args.operator_config.resolve()), "revision": operator["revision"],
                           "sha256": hashlib.sha256(config_bytes).hexdigest(),
                           "configured_rail": streamer["railsPath"], "streamer_time_scale": streamer["timeScale"],
                           "future": streamer["future"], "scene_end_s": physical["scene_end_s"]},
              "input_binding": {"data_root": str(args.data_root.resolve()), "configured_rail_matches": True},
              "loaded_modules": {module.__name__: {"path": module.__file__, "sha256": digest(module.__file__)}
                                 for module in (future_module, rail_module)},
              "coverage": checks, "all_registered_intervals_covered": all(c["satisfiable"] for c in checks),
              "analytic_quality": quality, "view": profile["view"], "admission": admission,
              "mixed_grid_model": {**mixed, "uncapped_samples": needed, "effective_samples": effective,
                                   "effective_dt_s": dt, "short_window_grid_points_at_origin": math.floor(mixed["short_horizon_s"]/dt)+1,
                                   "note": "workspace.ts arithmetic model, not browser execution; endpoint is not inserted"},
              "not_measured": profile["not_measured"]}
    # Do not replace earlier evidence, including failed coverage preflights.
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(report, indent=2, allow_nan=False)+"\n")
    print(json.dumps({"output": str(args.output), "coverage_satisfied": report["all_registered_intervals_covered"],
                      "analytic_cases": len(quality), "admitted_counts": [len(a["admitted_ids"]) for a in admission]}))
    return 0 if report["all_registered_intervals_covered"] else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=Path(__file__).with_suffix(".json"))
    parser.add_argument("--installation", type=Path, required=True)
    parser.add_argument("--rail", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--operator-config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
