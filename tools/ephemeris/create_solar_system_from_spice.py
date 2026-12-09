#!/usr/bin/env python3
"""Convert local NAIF/SPICE planetary kernels into CDE2 runtime inputs.

Outputs:
- a JSON snapshot in cm / cm/s / kg,
- an optional REBOUND SimulationArchive initial-state file,
- an optional versioned binary trajectory Rail (Hermite by default).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import struct
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from cde2.runtime.paths import runtime_paths
from cde2.runtime.time_basis import time_basis_from_epoch
from cde2.streams.rail_table import DEFAULT_RAIL_INTERPOLATION, DEFAULT_RAIL_SAMPLE_SECONDS

PATHS = runtime_paths()
DEFAULT_BODY_CONFIG = PATHS.app_root / "resources" / "ephemeris" / "body_constants.json"
DEFAULT_BSP = PATHS.ephemeris_root / "kernels" / "de440.bsp"
DEFAULT_TLS = PATHS.ephemeris_root / "kernels" / "naif0012.tls"
DEFAULT_SNAPSHOT_JSON = PATHS.temp_root / "ephemeris" / "outputs" / "solar_system_de440.json"
DEFAULT_REBOUND_OUTPUT = PATHS.temp_root / "ephemeris" / "outputs" / "solar_system_de440.bin"
DEFAULT_RAILS_OUTPUT = PATHS.temp_root / "ephemeris" / "rails" / "solar_system_de440.trk"

SNAPSHOT_SCHEMA = "cde2.solar_system.snapshot.v1"
RAILS_MAGIC = b"CDE2TRK1"
RAILS_SCHEMA = "cde2.trajectory_rails.v1"
SECONDS_PER_DAY = 86400.0
CM_PER_KM = 100000.0
G_CM3_KG_S2 = 6.67430e-5

UNIT_SCALE_FROM_KM = {
    "km": 1.0,
    "m": 1000.0,
    "cm": CM_PER_KM,
}


@dataclass(frozen=True)
class BodyDef:
    body_id: str
    display_name: str
    spice_target: str
    mass_kg: float
    radius_km: float
    group: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class BodyState:
    body: BodyDef
    position_km: tuple[float, float, float]
    velocity_km_s: tuple[float, float, float]


def load_spice_module() -> Any:
    try:
        import spiceypy as spice
    except Exception as exc:
        raise SystemExit(
            "Could not import spiceypy. Follow docs/windows-wsl-install.md "
            "and verify the environment with `.\\cde2.ps1 doctor`."
        ) from exc
    return spice


def load_rebound_module() -> Any:
    try:
        import rebound as rebound_module
    except Exception as exc:
        raise SystemExit(
            "Could not import the vendored REBOUND build. Follow "
            "docs/windows-wsl-install.md and run `.\\cde2.ps1 doctor`."
        ) from exc
    return rebound_module


def load_body_defs(path: Path, selected_ids: list[str] | None) -> list[BodyDef]:
    packet = json.loads(path.read_text(encoding="utf-8"))
    raw_bodies = packet.get("bodies", [])
    wanted = {item.lower() for item in selected_ids} if selected_ids else None
    bodies: list[BodyDef] = []
    known_ids: list[str] = []

    for item in raw_bodies:
        body_id = str(item["body_id"])
        known_ids.append(body_id)
        if wanted is not None and body_id.lower() not in wanted:
            continue
        bodies.append(
            BodyDef(
                body_id=body_id,
                display_name=str(item.get("display_name", body_id)),
                spice_target=str(item.get("spice_target", item.get("naif_id", body_id))),
                mass_kg=float(item["mass_kg"]),
                radius_km=float(item["radius_km"]),
                group=str(item.get("group", "unknown")),
                raw=item,
            )
        )

    if wanted is not None:
        found = {body.body_id.lower() for body in bodies}
        missing = sorted(wanted - found)
        if missing:
            raise SystemExit(f"Unknown body id(s): {', '.join(missing)}. Known ids: {', '.join(known_ids)}")
    if not bodies:
        raise SystemExit("No bodies selected.")
    return bodies


def normalize_epoch(epoch: str) -> str:
    value = epoch.strip()
    if value.upper().startswith("JD"):
        return value
    if "T" in value and " " not in value:
        value = value.replace("T", " ")
    if not any(token in value.upper().split() for token in ("UTC", "TDB", "ET")):
        value += " UTC"
    return value


def spice_time_basis(args: argparse.Namespace, et_start: float) -> dict[str, Any] | None:
    return time_basis_from_epoch(
        normalize_epoch(args.epoch),
        source="spice",
        et_seconds_tdb=et_start,
        strict=False,
    )


def split_kernel_paths(values: list[str]) -> list[Path]:
    tokens: list[str] = []
    for value in values:
        tokens.extend(part.strip() for part in re.split(r"[;\n]", value) if part.strip())
    if not tokens:
        tokens = [str(DEFAULT_BSP)]
    return [Path(token) for token in tokens]


def spk_load_rank(path: Path) -> int:
    name = path.name.lower()
    if re.fullmatch(r"de\d+s\.bsp", name):
        return 1
    if re.fullmatch(r"de\d+\.bsp", name):
        return 2
    return 0


def bsp_load_order(paths: list[Path]) -> list[Path]:
    # CSPICE searches the most recently loaded SPK first. Load broad planetary
    # kernels last so their complete SSB planet chains win over short support
    # segments bundled in satellite/small-body kernels.
    return sorted(paths, key=lambda path: (spk_load_rank(path), path.name.lower()))


def portable_path(value: Path | str) -> str:
    path = Path(value)
    if not path.is_absolute():
        return path.as_posix()
    resolved = path.resolve()
    mappings = (
        (PATHS.ephemeris_root.resolve(), Path("third_party") / "ephemeris"),
        (PATHS.temp_root.resolve(), Path("temp")),
        (PATHS.data_root.resolve(), Path("data")),
        (PATHS.app_root.resolve(), Path()),
    )
    for root, logical in mappings:
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        return (logical / relative).as_posix()
    return str(resolved)


@lru_cache(maxsize=None)
def _file_digest(path_text: str) -> tuple[int, str]:
    path = Path(path_text)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return path.stat().st_size, digest.hexdigest()


def file_identity(value: Path | str) -> dict[str, Any]:
    path = Path(value).resolve(strict=True)
    size, digest = _file_digest(str(path))
    return {
        "path": portable_path(path),
        "bytes": size,
        "sha256": digest,
    }


def source_metadata(args: argparse.Namespace) -> dict[str, Any]:
    metadata = {
        "bsp": [portable_path(path) for path in args.bsp_paths],
        "tls": portable_path(args.tls),
        "body_config": portable_path(args.body_config),
        "input_files": {
            "bsp": [file_identity(path) for path in args.bsp_paths],
            "tls": file_identity(args.tls),
            "body_config": file_identity(args.body_config),
        },
    }
    if hasattr(args, "bsp_load_paths"):
        metadata["bsp_load_order"] = [portable_path(path) for path in args.bsp_load_paths]
    return metadata


def validate_bsp_kernel(spice: Any, path: Path) -> None:
    try:
        object_ids = sorted(int(item) for item in spice.spkobj(str(path)))
    except Exception as exc:
        raise SystemExit(
            f"BSP kernel appears unreadable or incomplete: {path}\n"
            "Delete it or re-download it with tools/ephemeris/download_spice_kernels.py --force.\n"
            f"{exc}"
        ) from exc
    if not object_ids:
        raise SystemExit(f"BSP kernel contains no SPK objects: {path}")


def sample_states(spice: Any, bodies: list[BodyDef], et: float, frame: str, observer: str, abcorr: str) -> list[BodyState]:
    states: list[BodyState] = []
    for body in bodies:
        state, _light_time = spice.spkezr(body.spice_target, et, frame, abcorr, observer)
        states.append(
            BodyState(
                body=body,
                position_km=(float(state[0]), float(state[1]), float(state[2])),
                velocity_km_s=(float(state[3]), float(state[4]), float(state[5])),
            )
        )
    return states


def filter_available_bodies(spice: Any, bodies: list[BodyDef], et: float, args: argparse.Namespace) -> list[BodyDef]:
    available: list[BodyDef] = []
    skipped: list[str] = []
    for body in bodies:
        try:
            spice.spkezr(body.spice_target, et, args.frame, args.abcorr, args.observer)
        except Exception as exc:
            if args.strict_bodies:
                raise SystemExit(
                    f"SPICE state is unavailable for {body.body_id} ({body.spice_target}). "
                    f"Load a matching BSP kernel or remove the body from --bodies.\n{exc}"
                ) from exc
            skipped.append(f"{body.body_id}({body.spice_target})")
            continue
        available.append(body)
    if skipped:
        print(
            "[spice-convert] skipped bodies without loaded SPK coverage: "
            + ", ".join(skipped),
            file=sys.stderr,
            flush=True,
        )
    if not available:
        raise SystemExit("No selected bodies have SPICE coverage in the loaded kernels.")
    return available


def to_snapshot_body(state: BodyState) -> dict[str, Any]:
    body = state.body
    tags = {
        "group": body.group,
        "source": "spice",
        "barycenter": bool(body.raw.get("barycenter", False)),
    }
    if body.raw.get("requires_kernel"):
        tags["requires_kernel"] = body.raw["requires_kernel"]
    if body.raw.get("parent_body_id"):
        tags["parent_body_id"] = body.raw["parent_body_id"]
    return {
        "body_id": body.body_id,
        "display_name": body.display_name,
        "spice_target": body.spice_target,
        "mass_kg": body.mass_kg,
        "radius_cm": body.radius_km * CM_PER_KM,
        "position_cm": [component * CM_PER_KM for component in state.position_km],
        "velocity_cm_s": [component * CM_PER_KM for component in state.velocity_km_s],
        "tags": tags,
    }


def write_snapshot_json(path: Path, args: argparse.Namespace, et_start: float, states: list[BodyState]) -> None:
    packet = {
        "schema": SNAPSHOT_SCHEMA,
        "type": "post_jolt_state",
        "source": source_metadata(args),
        "epoch": normalize_epoch(args.epoch),
        "et_seconds_tdb": et_start,
        "frame": args.frame,
        "observer": args.observer,
        "abcorr": args.abcorr,
        "units": {"position": "cm", "velocity": "cm/s", "mass": "kg", "radius": "cm"},
        "bodies": [to_snapshot_body(state) for state in states],
    }
    time_basis = spice_time_basis(args, et_start)
    if time_basis is not None:
        packet["time_basis"] = time_basis
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(packet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[spice-convert] wrote snapshot JSON: {path}")


def write_rebound_input(path: Path, args: argparse.Namespace, et_start: float, states: list[BodyState]) -> None:
    rb = load_rebound_module()
    sim = rb.Simulation()
    sim.G = G_CM3_KG_S2
    sim.integrator = args.integrator

    for state in states:
        snapshot_body = to_snapshot_body(state)
        x, y, z = snapshot_body["position_cm"]
        vx, vy, vz = snapshot_body["velocity_cm_s"]
        sim.add(
            m=snapshot_body["mass_kg"],
            x=x,
            y=y,
            z=z,
            vx=vx,
            vy=vy,
            vz=vz,
            r=snapshot_body["radius_cm"],
            hash=state.body.body_id,
        )
    if args.move_to_com:
        sim.move_to_com()

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    sim.save_to_file(str(path))

    metadata_path = path.with_suffix(path.suffix + ".json")
    metadata = {
        "schema": "cde2.rebound_input.metadata.v1",
        "source_schema": SNAPSHOT_SCHEMA,
        "source": source_metadata(args),
        "epoch": normalize_epoch(args.epoch),
        "frame": args.frame,
        "observer": args.observer,
        "units": {"position": "cm", "velocity": "cm/s", "mass": "kg", "radius": "cm"},
        "G": G_CM3_KG_S2,
        "integrator": sim.integrator,
        "move_to_com": bool(args.move_to_com),
        "bodies": [to_snapshot_body(state) for state in states],
    }
    time_basis = spice_time_basis(args, et_start)
    if time_basis is not None:
        metadata["time_basis"] = time_basis
    metadata_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[spice-convert] wrote REBOUND input: {path}")
    print(f"[spice-convert] wrote REBOUND metadata: {metadata_path}")


def write_rails(path: Path, args: argparse.Namespace, spice: Any, bodies: list[BodyDef], et_start: float) -> None:
    duration = args.duration_days * SECONDS_PER_DAY
    sample_dt = args.sample_dt_hours * 3600.0
    hermite = getattr(args, "rail_interpolation", "linear-v1") == "hermite-v1"
    if not math.isfinite(duration) or not math.isfinite(sample_dt) or hermite and duration <= 0:
        raise SystemExit("Hermite Rail needs finite positive duration and interval")
    if duration < 0.0:
        raise SystemExit("--duration-days must be >= 0")
    if sample_dt <= 0.0:
        raise SystemExit("--sample-dt-hours must be > 0")

    requested_duration, requested_sample_dt = duration, sample_dt
    if hermite:
        # CSPICE accepts one Float64 absolute ET. The stored time geometry must
        # describe those actual evaluation epochs, especially the short tail.
        # Recording the unrounded requested duration produces a spurious slope
        # of roughly orbital_velocity * ET_roundoff / tail_length.
        duration = (et_start + duration) - et_start
        sample_dt = (et_start + sample_dt) - et_start
        if not math.isfinite(duration) or duration <= 0 or not math.isfinite(sample_dt) or sample_dt <= 0:
            raise SystemExit("Hermite Rail interval is not representable at the requested ET epoch")

    frame_count = int(math.floor(duration / sample_dt)) + 1
    if ((frame_count-1)*sample_dt != duration if hermite else abs((frame_count - 1) * sample_dt - duration) > 1e-9):
        frame_count += 1

    scale = UNIT_SCALE_FROM_KM[args.rails_units]
    rail_bodies = []
    for body in bodies:
        rail_body = {
            "body_id": body.body_id,
            "display_name": body.display_name,
            "spice_target": body.spice_target,
            "mass_kg": body.mass_kg,
            "radius": body.radius_km * scale,
            "group": body.group,
            "barycenter": bool(body.raw.get("barycenter", False)),
        }
        if body.raw.get("requires_kernel"):
            rail_body["requires_kernel"] = body.raw["requires_kernel"]
        if body.raw.get("parent_body_id"):
            rail_body["parent_body_id"] = body.raw["parent_body_id"]
        rail_bodies.append(rail_body)
    header = {
        "schema": "cde2.trajectory_rails.v2" if hermite else RAILS_SCHEMA,
        "version": 2 if hermite else 1,
        "source": source_metadata(args),
        "epoch": normalize_epoch(args.epoch),
        "et_start_seconds_tdb": et_start,
        "duration_seconds": duration,
        "sample_dt_seconds": sample_dt,
        "frame_count": frame_count,
        "body_count": len(bodies),
        "frame": args.frame,
        "observer": args.observer,
        "abcorr": args.abcorr,
        "units": {
            "time": "s",
            "position": args.rails_units,
            "velocity": f"{args.rails_units}/s",
            "mass": "kg",
            "radius": args.rails_units,
        },
        "state_components": ["x", "y", "z", "vx", "vy", "vz"],
        "interpolation": "hermite-v1" if hermite else "linear-v1",
        "bodies": rail_bodies,
    }
    time_basis = spice_time_basis(args, et_start)
    if time_basis is not None:
        header["time_basis"] = time_basis

    if hermite:
        header.update(t_start_seconds=0.0, t_end_seconds=duration,
                      requested_duration_seconds=requested_duration,
                      requested_sample_dt_seconds=requested_sample_dt)

    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.write(b"CDE2TRK2" if hermite else RAILS_MAGIC)
        f.write(struct.pack("<I", len(header_bytes)))
        f.write(header_bytes)
        import numpy as np
        frames_per_block = max(1, min(1024, (4 * 1024 ** 2) // (48 * max(1, len(bodies)))))
        for first in range(0, frame_count, frames_per_block):
            stop = min(frame_count, first + frames_per_block)
            offsets = np.minimum(np.arange(first, stop, dtype=np.float64) * sample_dt, duration)
            epochs = et_start + offsets
            if hermite and np.any(epochs - et_start != offsets):
                raise SystemExit("Hermite Rail knot interval loses representability over the requested coverage")
            block = np.empty((stop-first, len(bodies), 6), dtype="<f8")
            for i, body in enumerate(bodies):
                states, _ = spice.spkezr(body.spice_target, epochs, args.frame, args.abcorr, args.observer)
                block[:, i] = states
            block *= scale
            f.write(memoryview(block).cast("B"))
            if args.progress and (first == 0 or stop == frame_count or first // args.progress != stop // args.progress):
                print(f"[spice-convert] rail frame {stop}/{frame_count}", flush=True)

    mib = path.stat().st_size / (1024 * 1024)
    from cde2.streams.rail_table import RailTable
    validated = RailTable(path, verify_all=True)
    validated.close()
    print(f"[spice-convert] wrote {header['interpolation']} rails: {path} ({mib:.2f} MiB)")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Convert local SPICE kernels into CDE2 solar-system inputs.")
    parser.add_argument(
        "--bsp",
        action="append",
        default=[],
        help="Local SPK .bsp kernel. May be repeated; semicolon/newline-separated lists are also accepted.",
    )
    parser.add_argument("--tls", default=str(DEFAULT_TLS), help="Local leap-seconds .tls kernel.")
    parser.add_argument("--body-config", default=str(DEFAULT_BODY_CONFIG), help="Body constants JSON.")
    parser.add_argument("--epoch", default="2026-05-21 00:00:00 UTC", help="Epoch accepted by SPICE, e.g. UTC date or JD.")
    parser.add_argument("--bodies", nargs="*", help="Body ids from body_constants.json. Default: all.")
    parser.add_argument("--frame", default="ECLIPJ2000", help="SPICE reference frame.")
    parser.add_argument("--observer", default="SSB", help="SPICE observer, usually SSB or SOLAR SYSTEM BARYCENTER.")
    parser.add_argument("--abcorr", default="NONE", help="SPICE aberration correction.")
    parser.add_argument("--strict-bodies", action="store_true", help="Fail instead of skipping bodies missing from the loaded BSP kernels.")
    parser.add_argument("--snapshot-json", default=str(DEFAULT_SNAPSHOT_JSON), help="Output snapshot JSON path. Use empty string to skip.")
    parser.add_argument("--rebound-output", default=str(DEFAULT_REBOUND_OUTPUT), help="Output REBOUND .bin path. Use empty string to skip.")
    parser.add_argument("--integrator", default="ias15", help="Integrator stored in the REBOUND input.")
    parser.add_argument("--move-to-com", action="store_true", help="Shift the REBOUND snapshot to center-of-mass coordinates.")
    parser.add_argument("--rails-output", default="", help="Optional versioned trajectory Rail output path.")
    parser.add_argument("--duration-days", type=float, default=365.0, help="Rail bake duration in days.")
    parser.add_argument("--sample-dt-hours", type=float, default=DEFAULT_RAIL_SAMPLE_SECONDS / 3600.0,
                        help="Rail sample interval in hours (default: 120 seconds).")
    parser.add_argument("--rails-units", choices=sorted(UNIT_SCALE_FROM_KM), default="cm", help="Rail position/velocity units.")
    parser.add_argument("--rail-interpolation", choices=("linear-v1", "hermite-v1"), default=DEFAULT_RAIL_INTERPOLATION,
                        help="Physical Rail policy; default Hermite writes CDE2TRK2. Use linear-v1 explicitly for legacy generation.")
    parser.add_argument("--progress", type=int, default=24, help="Print rail progress every N frames; 0 disables periodic progress.")
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    args.bsp_paths = split_kernel_paths(args.bsp)
    tls = Path(args.tls)
    for bsp in args.bsp_paths:
        if not bsp.exists():
            raise SystemExit(f"Missing BSP kernel: {bsp}. Run tools/ephemeris/download_spice_kernels.py first.")
    if not tls.exists():
        raise SystemExit(f"Missing TLS kernel: {tls}. Run tools/ephemeris/download_spice_kernels.py first.")

    bodies = load_body_defs(Path(args.body_config), args.bodies)
    spice = load_spice_module()
    for bsp in args.bsp_paths:
        validate_bsp_kernel(spice, bsp)
    spice.furnsh(str(tls))
    args.bsp_load_paths = bsp_load_order(args.bsp_paths)
    if args.bsp_load_paths != args.bsp_paths:
        print(
            "[spice-convert] SPK load order: "
            + " -> ".join(str(path) for path in args.bsp_load_paths),
            flush=True,
        )
    for bsp in args.bsp_load_paths:
        spice.furnsh(str(bsp))
    try:
        et_start = float(spice.str2et(normalize_epoch(args.epoch)))
        bodies = filter_available_bodies(spice, bodies, et_start, args)
        states = sample_states(spice, bodies, et_start, args.frame, args.observer, args.abcorr)
        print(
            f"[spice-convert] sampled {len(states)} bodies at {normalize_epoch(args.epoch)} "
            f"(ET={et_start:.6f})"
        )
        if args.snapshot_json:
            write_snapshot_json(Path(args.snapshot_json), args, et_start, states)
        if args.rebound_output:
            write_rebound_input(Path(args.rebound_output), args, et_start, states)
        if args.rails_output:
            write_rails(Path(args.rails_output), args, spice, bodies, et_start)
    finally:
        spice.kclear()


if __name__ == "__main__":
    main()
