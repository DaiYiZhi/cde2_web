#!/usr/bin/env python3
"""Download the local NAIF/SPICE kernels used by CDE2 conversion scripts."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "data" / "ephemeris"

KERNELS = {
    "de440": {
        "filename": "de440.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440.bsp",
        "description": "JPL DE440 planetary SPK kernel, about 114 MiB",
    },
    "de440s": {
        "filename": "de440s.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp",
        "description": "Short DE440 planetary SPK kernel, about 31 MiB",
    },
    "naif0012": {
        "filename": "naif0012.tls",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/lsk/naif0012.tls",
        "description": "NAIF leap-seconds kernel",
    },
    "mars_moons": {
        "filename": "mar099s.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/mar099s.bsp",
        "description": "Mars satellite SPK kernel, Phobos/Deimos, about 64 MiB",
    },
    "jupiter_moons": {
        "filename": "jup349.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/jup349.bsp",
        "description": "Jupiter satellite SPK kernel, about 93 MiB",
    },
    "saturn_moons": {
        "filename": "sat459.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/sat459.bsp",
        "description": "Saturn satellite SPK kernel, about 80 MiB",
    },
    "pluto_moons": {
        "filename": "plu060.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/plu060.bsp",
        "description": "Pluto system satellite SPK kernel, about 129 MiB",
    },
    "asteroids_300": {
        "filename": "codes_300ast_20100725.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/asteroids/codes_300ast_20100725.bsp",
        "description": "300-asteroid SPK kernel, about 59 MiB",
    },
}


def download(url: str, destination: Path, force: bool) -> None:
    if destination.exists() and not force:
        print(f"[spice-download] exists, skipping: {destination}")
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix(destination.suffix + ".part")
    print(f"[spice-download] downloading {url}")
    print(f"[spice-download] -> {destination}")

    with urlopen(url) as response, tmp.open("wb") as f:
        total_header = response.headers.get("Content-Length")
        total = int(total_header) if total_header else 0
        read = 0
        next_report = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            read += len(chunk)
            if total:
                percent = int(read * 100 / total)
                if percent >= next_report:
                    print(f"[spice-download] {percent:3d}% ({read / (1024 * 1024):.1f} MiB)", flush=True)
                    next_report += 10
            elif read >= next_report:
                print(f"[spice-download] {read / (1024 * 1024):.1f} MiB", flush=True)
                next_report += 10 * 1024 * 1024

    tmp.replace(destination)
    print(f"[spice-download] wrote {destination} ({destination.stat().st_size / (1024 * 1024):.1f} MiB)")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download local SPICE kernels for CDE2.")
    parser.add_argument("--output-dir", default=str(DEFAULT_DIR), help="Directory for kernel files.")
    parser.add_argument(
        "--kernel",
        action="append",
        choices=sorted(KERNELS),
        help="Kernel to download. May be repeated. Default: de440 and naif0012.",
    )
    parser.add_argument("--force", action="store_true", help="Re-download existing files.")
    parser.add_argument("--list", action="store_true", help="List known kernels and exit.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.list:
        for key, meta in KERNELS.items():
            print(f"{key}: {meta['filename']} - {meta['description']}")
            print(f"  {meta['url']}")
        return

    selected = args.kernel or ["de440", "naif0012"]
    output_dir = Path(args.output_dir)
    try:
        for key in selected:
            meta = KERNELS[key]
            download(meta["url"], output_dir / meta["filename"], args.force)
    except KeyboardInterrupt:
        print("\n[spice-download] interrupted", file=sys.stderr)
        raise SystemExit(130)


if __name__ == "__main__":
    main()
