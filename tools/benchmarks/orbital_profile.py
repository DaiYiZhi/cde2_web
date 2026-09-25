"""One explicitly instrumented P0 workload for external profilers.

This is attribution only, never a normal latency sample. Launched through
managed WSL; external profilers own any duration limit and their own child.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile

from orbital_p0 import fixture
from cde2.maneuvers.preview import calculate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flight-core", type=Path, required=True)
    parser.add_argument("--rail", type=Path, required=True)
    parser.add_argument("--horizon", type=float, default=3600)
    parser.add_argument("--samples", type=int, default=256)
    args = parser.parse_args()
    os.environ["CDE2_FLIGHT_CORE"] = str(args.flight_core.resolve(strict=True))
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    spec = {"id": "adopted-earth-profile", "sources": 1, "crafts": 1,
            "horizon_s": args.horizon, "samples": args.samples, "epoch_s": 0}
    with tempfile.TemporaryDirectory(prefix="p0-profile-") as folder:
        _, snapshot = fixture(Path(folder), spec, args.rail.resolve(strict=True))
        print(json.dumps({"phase": "start", "spec": spec}), flush=True)
        def progress(value):
            print(json.dumps({"phase": "progress", "coverage_end_s": value["coverage_end_s"],
                              "diagnostics": value["diagnostics"], "timings_ms": value["timings_ms"]}), flush=True)
        result = calculate(snapshot, {"command": "maneuver.preview", "purpose": "confirm",
                           "horizon_s": args.horizon, "samples": args.samples,
                           "required_body_ids": ["ship", "earth"], "_diagnostics": True}, on_progress=progress)
        print(json.dumps({"phase": "complete", "diagnostics": result["diagnostics"],
                          "timings_ms": result["timings_ms"]}), flush=True)


if __name__ == "__main__":
    main()
