#!/usr/bin/env python3
"""Run multiple GMAT scripts concurrently with GmatConsole."""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def _default_app_root() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "CDE2"
    return Path.home() / "AppData" / "Local" / "CDE2"


DEFAULT_GMAT_CONSOLE = _default_app_root() / "gmat" / "R2026a" / "bin" / "GmatConsole.exe"
DEFAULT_OUTPUT_DIR = _default_app_root() / "logs" / "gmat-batch"


@dataclasses.dataclass(frozen=True)
class GmatJobResult:
    index: int
    script: str
    command: list[str]
    returncode: int
    elapsed_sec: float
    stdout_file: str
    logfile: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run independent GMAT scripts in parallel. This is process-level "
            "parallelism for sweeps, Monte Carlo cases, dispersion studies, "
            "and other embarrassingly parallel GMAT workloads."
        )
    )
    parser.add_argument(
        "--gmat-console",
        default=str(DEFAULT_GMAT_CONSOLE),
        help="Path to GmatConsole.exe.",
    )
    parser.add_argument(
        "--script",
        action="append",
        default=[],
        help="GMAT .script file to run. May be repeated.",
    )
    parser.add_argument(
        "--script-list",
        action="append",
        default=[],
        help="Text file containing GMAT script paths, one per line. Relative paths resolve from the list file.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=max(1, min(4, (os.cpu_count() or 2) - 1)),
        help="Maximum number of concurrent GmatConsole processes.",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory for per-job stdout files, GMAT log files, and summary JSON.",
    )
    parser.add_argument(
        "--startup-file",
        default="",
        help="Optional GMAT startup file passed via --startup_file.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=0.0,
        help="Per-script timeout in seconds. 0 disables timeout.",
    )
    parser.add_argument(
        "--verbose",
        choices=("on", "off"),
        default="off",
        help="GmatConsole --verbose setting.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the commands that would be launched without running GMAT.",
    )
    return parser.parse_args()


def script_list_paths(path: Path) -> list[Path]:
    base = path.resolve().parent
    scripts: list[Path] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        script = Path(line)
        if not script.is_absolute():
            script = base / script
        scripts.append(script)
    return scripts


def collect_scripts(args: argparse.Namespace) -> list[Path]:
    scripts: list[Path] = []
    for raw in args.script:
        scripts.extend(split_path_list(raw))
    for raw in args.script_list:
        for list_path in split_path_list(raw):
            path = Path(list_path)
            if not path.exists():
                raise SystemExit(f"Script list does not exist: {path}")
            scripts.extend(script_list_paths(path))

    unique: list[Path] = []
    seen: set[str] = set()
    for script in scripts:
        resolved = script.resolve()
        key = str(resolved).lower() if os.name == "nt" else str(resolved)
        if key in seen:
            continue
        seen.add(key)
        unique.append(resolved)

    if not unique:
        raise SystemExit("No GMAT scripts were provided. Use --script or --script-list.")

    missing = [path for path in unique if not path.exists()]
    if missing:
        text = "\n".join(str(path) for path in missing)
        raise SystemExit(f"GMAT script file(s) not found:\n{text}")
    return unique


def split_path_list(value: str) -> list[Path]:
    return [Path(part.strip()) for part in value.replace("\n", ";").split(";") if part.strip()]


def resolve_output_dir(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def safe_job_name(index: int, script: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", script.stem).strip("._") or "script"
    digest = hashlib.sha1(str(script).encode("utf-8")).hexdigest()[:8]
    return f"{index:04d}_{stem}_{digest}"


def build_command(args: argparse.Namespace, script: Path, logfile: Path) -> list[str]:
    command = [
        str(Path(args.gmat_console).resolve()),
        "--run",
        str(script),
        "--logfile",
        str(logfile),
        "--verbose",
        args.verbose,
    ]
    if args.startup_file:
        command += ["--startup_file", str(Path(args.startup_file).resolve())]
    return command


def run_one(args: argparse.Namespace, index: int, script: Path, output_dir: Path) -> GmatJobResult:
    job_name = safe_job_name(index, script)
    stdout_file = output_dir / f"{job_name}.stdout.txt"
    logfile = output_dir / f"{job_name}.gmat.log"
    command = build_command(args, script, logfile)
    timeout = args.timeout if args.timeout and args.timeout > 0 else None

    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=Path(args.gmat_console).resolve().parent,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        stdout_file.write_text(completed.stdout or "", encoding="utf-8")
        returncode = completed.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        stdout_file.write_text(stdout + f"\n[gmat-batch] timeout after {timeout} seconds\n", encoding="utf-8")
        returncode = 124

    elapsed = time.monotonic() - started
    return GmatJobResult(
        index=index,
        script=str(script),
        command=command,
        returncode=returncode,
        elapsed_sec=elapsed,
        stdout_file=str(stdout_file),
        logfile=str(logfile),
    )


def main() -> None:
    args = parse_args()
    gmat_console = Path(args.gmat_console)
    if not gmat_console.exists():
        raise SystemExit(f"GmatConsole.exe not found: {gmat_console}")

    scripts = collect_scripts(args)
    jobs = max(1, min(args.jobs, len(scripts)))
    output_dir = resolve_output_dir(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    dry_commands = [
        build_command(args, script, output_dir / f"{safe_job_name(i, script)}.gmat.log")
        for i, script in enumerate(scripts, start=1)
    ]
    if args.dry_run:
        print(f"[gmat-batch] dry run: {len(scripts)} script(s), jobs={jobs}")
        for command in dry_commands:
            print(format_command(command))
        return

    print(f"[gmat-batch] running {len(scripts)} script(s) with jobs={jobs}")
    print(f"[gmat-batch] output: {output_dir}")
    results: list[GmatJobResult] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {
            pool.submit(run_one, args, index, script, output_dir): (index, script)
            for index, script in enumerate(scripts, start=1)
        }
        for future in concurrent.futures.as_completed(futures):
            index, script = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # pragma: no cover - defensive process boundary
                print(f"[gmat-batch] FAILED {index}: {script} ({exc})")
                raise
            results.append(result)
            status = "ok" if result.returncode == 0 else f"exit {result.returncode}"
            print(f"[gmat-batch] {status}: {script} ({result.elapsed_sec:.2f}s)")

    results.sort(key=lambda item: item.index)
    summary = {
        "schema": "cde2.gmat_batch.v1",
        "gmat_console": str(gmat_console.resolve()),
        "jobs": jobs,
        "output_dir": str(output_dir.resolve()),
        "results": [dataclasses.asdict(result) for result in results],
    }
    summary_path = output_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    failures = [result for result in results if result.returncode != 0]
    print(f"[gmat-batch] summary: {summary_path}")
    if failures:
        print(f"[gmat-batch] failed jobs: {len(failures)}")
        raise SystemExit(1)


def format_command(command: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    return " ".join(shell_quote(part) for part in command)


def shell_quote(value: str) -> str:
    if not value or any(ch.isspace() or ch in "'\"$`" for ch in value):
        return "'" + value.replace("'", "'\\''") + "'"
    return value


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
