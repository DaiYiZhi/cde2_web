"""Dashboard numerical enrichment/JSON diagnostic; invoke through managed WSL."""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import time

from maneuver_preview import distribution


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flight-core", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ["CDE2_FLIGHT_CORE"] = str(args.flight_core.resolve(strict=True))
    from cde2.dashboard.native import compute_frame
    from cde2.dashboard.orbital import compute_orbital_elements
    from cde2.dashboard.__main__ import _compute_gravity_acceleration
    from cde2.dashboard.server import _json_safe
    rows = []
    for count in (2, 10, 100, 1000):
        bodies = [{"idx": i, "x": i*7e6, "y": i*13., "z": i*3., "vx": 0., "vy": 7500. if i else 0.,
                   "vz": 1., "m": 5.972168e24 if i == 0 else (1e15 if i < 32 else 0)}
                  for i in range(count)]
        for backend in ("python", "native"):
            os.environ["CDE2_FLIGHT_BACKEND"] = backend
            durations, encoding = [], []
            for i in range(21):
                began = time.perf_counter()
                if backend == "native":
                    orbits, gravity = compute_frame(bodies, 6.6743e-11)
                else:
                    orbits = compute_orbital_elements(6.6743e-11, bodies)
                    gravity = _compute_gravity_acceleration(bodies, 6.6743e-11)
                durations.append((time.perf_counter()-began)*1000)
                packet = {"type": "state", "t": 0, "bodies": [
                    {**b, "orbit": orb, "gax": gravity[b["idx"]][0], "gay": gravity[b["idx"]][1],
                     "gaz": gravity[b["idx"]][2]} for b, orb in zip(bodies, orbits)]}
                began = time.perf_counter()
                wire = json.dumps(_json_safe(packet), ensure_ascii=False, allow_nan=False)
                encoding.append((time.perf_counter()-began)*1000)
            row = {"bodies": count, "sources": min(32,count), "backend": backend,
                   "numeric_ms": distribution(durations[1:]), "json_ms": distribution(encoding[1:]),
                   "wire_bytes": len(wire.encode()), "fixture_sha256": hashlib.sha256(json.dumps(bodies,sort_keys=True).encode()).hexdigest()}
            rows.append(row)
            print(json.dumps(row), flush=True)
    report = {"schema": "cde2.dashboard-benchmark.v1", "warm_repeats": 20,
        "scope": "Python frame packing + numeric call + result dictionaries; JSON separately; no network/browser",
        "python": platform.python_version(), "library_sha256": hashlib.sha256(args.flight_core.read_bytes()).hexdigest(),
        "orjson_available": importlib.util.find_spec("orjson") is not None, "cases": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
