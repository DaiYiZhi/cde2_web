"""Replay encounter snapshots through a staged Godot client. Run via managed WSL exec."""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from cde2.game import godot_binary
from cde2.game.ships import ShipCatalog


ROOT = Path(__file__).resolve().parents[2]


def snapshot(count):
    scene = json.loads((ROOT / "examples/inputs/earth_moon_encounter.json").read_text())
    catalog = ShipCatalog(ROOT / "resources/ships/catalog.json")
    bindings = catalog.bind(scene["bodies"])
    bodies = [dict(id=b["body_id"], name=b["display_name"], radius=b["radius"],
                   primary=b["tags"].get("primary", ""), position=b["position"]) for b in scene["bodies"]]
    player, traffic = (scene["encounter"][key] for key in ("player", "traffic"))
    tags = next(b["tags"] for b in scene["bodies"] if b["body_id"] == player)
    fuel = tags["maneuver_fuel_mass_kg"]
    indexed = {b["id"]: b for b in bodies}
    origin = indexed[player]["position"]
    moon = indexed["moon"]["position"]
    for i in range(10, count):
        angle = i * math.tau / count
        if i < 72:  # Two encounter ships plus 62 nearby instances in the stress case.
            point = [origin[0] + 40 * math.cos(i), origin[1] + 8 * (i - 41), origin[2] + 35 * math.sin(i)]
        else:
            point = [moon[0] + 1.95e6 * math.cos(angle), moon[1] + 1.95e6 * math.sin(angle), moon[2]]
        bodies.append(dict(id=f"extra-{i}", name=f"船 {i}", radius=5.5, primary="moon", position=point))
    return dict(session="replay", player=player, traffic=traffic, bodies=bodies, time_s=0.0,
                paused=False, speed=1, outcome="approach", distance=math.dist(origin, indexed[traffic]["position"]),
                fuel=fuel, fleet_count=count, preview=None, last_burn=None, events=[],
                remaining_delta_v_m_s=catalog.types[bindings[player]].remaining_delta_v(tags["maneuver_dry_mass_kg"], fuel),
                ship_visuals=catalog.visuals(bindings))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ROOT / "src/frontend/godot",
                        help="Godot project directory, e.g. the godot/ directory of a Release installation")
    parser.add_argument("--ships", type=int, nargs="+", default=[10, 1024])
    parser.add_argument("--headless", action="store_true", help="CPU-only diagnostic")
    parser.add_argument("--wire", choices=("binary", "legacy-json"), default="binary",
                        help="Use legacy-json when replaying a client from before the G3P1 protocol")
    args = parser.parse_args()
    binary = godot_binary()
    if not binary or any(n < 10 for n in args.ships):
        parser.error("requires Godot 4.6 and at least ten ships per case")
    for count in args.ships:
        with tempfile.TemporaryDirectory(prefix="cde2-godot-bench-") as tmp:
            project = shutil.copytree(args.project, Path(tmp) / "project", ignore=shutil.ignore_patterns(".godot"))
            (project / "snapshot.json").write_text(json.dumps(snapshot(count), ensure_ascii=False))
            shutil.copyfile(Path(__file__).with_suffix(".gd"), project / "replay.gd")
            command = [binary, "--path", str(project), "--script", "res://replay.gd", "--disable-vsync",
                       "--audio-driver", "Dummy"]
            if args.headless:
                command.append("--headless")
            result = subprocess.run(command, capture_output=True, text=True, timeout=120,
                                    env={**os.environ, "XDG_DATA_HOME": str(Path(tmp) / "data"),
                                         "CDE2_BENCH_WIRE": args.wire})
            print(result.stdout, end="", flush=True)
            if result.stderr:
                print(result.stderr, end="", flush=True)
            if result.returncode or "SCRIPT ERROR:" in result.stderr or "ERROR:" in result.stderr or (
                    result.stdout.count("CDE2_GODOT_BENCH ") != 3):
                raise SystemExit("incomplete Godot replay")


if __name__ == "__main__":
    main()
