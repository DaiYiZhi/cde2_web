#!/usr/bin/env python3
"""Download and install the required NASA GMAT runtime for cde2_web."""

from __future__ import annotations

import argparse
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VERSION = "R2026a"
DEFAULT_ROOT = ROOT / "third_party" / "gmat"
SOURCEFORGE_BASE = "https://downloads.sourceforge.net/project/gmat/GMAT"


def gmat_url(version: str) -> str:
    return f"{SOURCEFORGE_BASE}/GMAT-{version}/gmat-win-{version}.zip"


def download(url: str, output: Path, force: bool = False) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not force:
        print(f"[gmat-download] using existing {output}")
        return

    part = output.with_suffix(output.suffix + ".part")
    if part.exists():
        part.unlink()

    print(f"[gmat-download] downloading {url}")
    print(f"[gmat-download] -> {output}")
    with urllib.request.urlopen(url, timeout=60) as response, part.open("wb") as f:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        next_report = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if done >= next_report:
                if total:
                    pct = done * 100.0 / total
                    print(f"[gmat-download] {pct:5.1f}% ({done / 1048576:.1f} MiB)")
                else:
                    print(f"[gmat-download] {done / 1048576:.1f} MiB")
                next_report = done + 64 * 1024 * 1024

    part.replace(output)


def extract(zip_path: Path, install_dir: Path, force: bool = False) -> None:
    exe = install_dir / "bin" / "GMAT.exe"
    console = install_dir / "bin" / "GmatConsole.exe"
    if exe.exists() and console.exists() and not force:
        print(f"[gmat-download] installed GMAT already exists at {install_dir}")
        return

    if install_dir.exists() and force:
        shutil.rmtree(install_dir)
    install_dir.mkdir(parents=True, exist_ok=True)
    print(f"[gmat-download] extracting {zip_path}")
    print(f"[gmat-download] -> {install_dir}")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(install_dir)

    validate_install(install_dir)


def validate_install(install_dir: Path) -> None:
    exe = install_dir / "bin" / "GMAT.exe"
    console = install_dir / "bin" / "GmatConsole.exe"
    missing = [path for path in (exe, console) if not path.exists()]
    if missing:
        missing_text = "\n".join(str(path) for path in missing)
        raise SystemExit(f"GMAT install is incomplete; missing:\n{missing_text}")
    print(f"[gmat-download] GMAT GUI: {exe}")
    print(f"[gmat-download] GMAT console: {console}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download the required NASA GMAT Windows runtime.")
    parser.add_argument("--version", default=DEFAULT_VERSION, help=f"GMAT release version (default: {DEFAULT_VERSION})")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="GMAT staging root under the project.")
    parser.add_argument("--install-dir", default="", help="Exact install directory; default is <root>/<version>.")
    parser.add_argument("--force", action="store_true", help="Redownload and re-extract even if files exist.")
    parser.add_argument("--check", action="store_true", help="Only validate the expected install.")
    parser.add_argument("--no-extract", action="store_true", help="Download the zip but do not extract it.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    root = Path(args.root)
    version = str(args.version)
    zip_path = root / "downloads" / f"gmat-win-{version}.zip"
    install_dir = Path(args.install_dir) if args.install_dir else root / version

    if args.check:
        validate_install(install_dir)
        return

    download(gmat_url(version), zip_path, force=args.force)
    if not args.no_extract:
        extract(zip_path, install_dir, force=args.force)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
