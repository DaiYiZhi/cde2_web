#!/usr/bin/env python3
"""Create the source archive from the Linux side of the hybrid workspace."""

from __future__ import annotations

import argparse
import fnmatch
import os
from pathlib import Path
import re
import shutil
import tempfile


ARCHIVE_DIRECTORY = "CDE2_SourceBuild"
ROOT_EXCLUDED_NAMES = {
    ".git",
    ".conda",
    ".claude",
    ".codex",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".vs",
    ".vscode",
    ".worktrees",
    "node_modules",
    "third_party",
    "temp",
    "dist",
    "out",
    "build",
    "bin",
    "obj",
    "cache",
    "log",
    "logs",
    ARCHIVE_DIRECTORY,
}
EXCLUDED_DIRECTORY_PATTERNS = (
    "__pycache__",
    "*.egg-info",
    "Intermediate",
    "Binaries",
    "Saved",
    "DerivedDataCache",
    "lib-debug",
    "lib-development",
    "lib-shipping",
    "lib-test",
)
EXCLUDED_FILE_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.pyd",
    "*.dll",
    "*.exe",
    "*.lib",
    "*.exp",
    "*.obj",
    "*.ilk",
    "*.pdb",
    "*.idb",
    "*.tlog",
    "*.lastbuildstate",
    "*.log",
    "*.tmp",
)
EPHEMERIS_DOWNLOAD_SUFFIXES = frozenset(
    (".bc", ".bpc", ".bsp", ".tf", ".ti", ".tls", ".tm", ".tpc")
)
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def environment_path(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else fallback


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=environment_path("CDE2_SOURCE_ROOT", Path(__file__).resolve().parents[1]),
        help="Repository source root (defaults to CDE2_SOURCE_ROOT).",
    )
    parser.add_argument("--version", required=True, help="Safe archive version suffix.")
    parser.add_argument(
        "--package-root",
        type=Path,
        default=None,
        help="Output directory (defaults to ROOT/dist).",
    )
    return parser.parse_args()


def matches_any(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def stage_source(root: Path, stage_dir: Path) -> None:
    stage_dir.mkdir(parents=True)
    for current_dir, directory_names, file_names in os.walk(root, topdown=True):
        current = Path(current_dir)
        relative_dir = current.relative_to(root)

        kept_directories: list[str] = []
        for name in sorted(directory_names):
            if relative_dir == Path(".") and name in ROOT_EXCLUDED_NAMES:
                continue
            if matches_any(name, EXCLUDED_DIRECTORY_PATTERNS):
                continue
            kept_directories.append(name)
        directory_names[:] = kept_directories

        destination_dir = stage_dir / relative_dir
        destination_dir.mkdir(parents=True, exist_ok=True)
        for name in sorted(file_names):
            if matches_any(name, EXCLUDED_FILE_PATTERNS):
                continue
            source = current / name
            if (
                (
                    relative_dir == Path("data/ephemeris")
                    or Path("data/ephemeris") in relative_dir.parents
                )
                and source.suffix.casefold() in EPHEMERIS_DOWNLOAD_SUFFIXES
            ):
                continue
            destination = destination_dir / name
            shutil.copy2(source, destination, follow_symlinks=False)


def main() -> int:
    args = parse_args()
    if not VERSION_PATTERN.fullmatch(args.version):
        raise SystemExit(
            "--version must start with an alphanumeric character and contain only "
            "letters, digits, dots, underscores, or hyphens"
        )

    root = args.root.resolve(strict=True)
    if not (root / ".git").exists():
        raise SystemExit(f"repository root does not contain .git: {root}")

    package_root = (args.package_root or (root / "dist")).expanduser().resolve()
    runtime_root = environment_path("CDE2_RUNTIME_ROOT", root).resolve()
    stage_parent = runtime_root / "temp" / "package-stage"
    stage_parent.mkdir(parents=True, exist_ok=True)
    stage_root = Path(tempfile.mkdtemp(prefix="source-", dir=stage_parent))
    stage_dir = stage_root / ARCHIVE_DIRECTORY
    archive_base = package_root / f"{ARCHIVE_DIRECTORY}-{args.version}"
    archive_path = Path(f"{archive_base}.zip")

    package_root.mkdir(parents=True, exist_ok=True)
    try:
        stage_source(root, stage_dir)
        if archive_path.exists():
            archive_path.unlink()
        shutil.make_archive(
            str(archive_base),
            "zip",
            root_dir=stage_root,
            base_dir=ARCHIVE_DIRECTORY,
        )
        print(f"[package] Wrote {archive_path}")
    finally:
        if stage_root.exists():
            shutil.rmtree(stage_root)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
