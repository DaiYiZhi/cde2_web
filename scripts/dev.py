#!/usr/bin/env python3
"""Cross-platform developer entry point for the CDE2 web/runtime workspace.

The Linux/WSL environment is declared in ``environment-wsl.yml``.  Windows
PowerShell scripts remain thin compatibility wrappers around this module so
that command behavior and artifact discovery stay identical on both systems.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
WSL_ENV_NAME = "cde2-wsl"
BUILD_CONFIGS = ("Debug", "Release", "Distribution")
QUICK_TESTS = (
    "test_binary_protocol.py",
    "test_time_basis.py",
    "test_runtime_timing.py",
    "test_maneuver_protocol.py",
    "test_maneuver_runtime.py",
    "test_gmat_runtime_setup.py",
    "test_rebound_ephemeris.py",
)
DISCOVERED_TEST_PATTERNS = (
    "test_operator_*.py",
    "test_gmat_bridge_*.py",
)


class DevError(RuntimeError):
    """A user-actionable developer command failure."""


def _display_command(argv: Sequence[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(list(argv))
    return shlex.join(argv)


def run_checked(
    argv: Sequence[str | os.PathLike[str]],
    *,
    root: Path = DEFAULT_ROOT,
    label: str | None = None,
    env: dict[str, str] | None = None,
) -> None:
    command = [os.fspath(value) for value in argv]
    child_env = (env or os.environ).copy()
    if platform.system() == "Linux":
        native_temp = root / "temp" / "build" / "linux" / "tmp"
        native_temp.mkdir(parents=True, exist_ok=True)
        for name in ("TMPDIR", "TEMP", "TMP"):
            child_env[name] = str(native_temp)
    print(f"[dev] {label or command[0]}: {_display_command(command)}", flush=True)
    subprocess.run(command, cwd=root, env=child_env, check=True)


def _tool(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise DevError(f"required tool was not found on PATH: {name}")
    return executable


def _npm() -> str:
    # ``shutil.which`` resolves npm.cmd on Windows and npm on Linux, keeping
    # the public command platform-neutral.
    return _tool("npm")


def jolt_executable_name(system: str | None = None) -> str:
    return "JoltConsumer.exe" if (system or platform.system()) == "Windows" else "JoltConsumer"


def platform_key(system: str | None = None) -> str:
    return "windows" if (system or platform.system()) == "Windows" else "linux"


def canonical_jolt_path(root: Path, config: str, system: str | None = None) -> Path:
    return root / "temp" / "bin" / platform_key(system) / config / jolt_executable_name(system)


def jolt_build_dir(root: Path, config: str, system: str | None = None) -> Path:
    key = platform_key(system)
    base = root / "temp" / "build" / key / "jolt-consumer"
    # Linux uses a single-config Ninja tree per configuration. Windows keeps
    # one multi-config CMake tree and selects the configuration at build time.
    return base / config if key == "linux" else base


def _jolt_candidates(root: Path, config: str) -> tuple[Path, ...]:
    build_dir = jolt_build_dir(root, config)
    executable = jolt_executable_name()
    candidates = (
        build_dir / config / executable,
        build_dir / executable,
    )
    return tuple(dict.fromkeys(candidates))


def build_jolt(root: Path, config: str, jobs: int | None = None) -> Path:
    source_dir = root / "JoltPhysics-master" / "Build"
    if not source_dir.is_dir():
        raise DevError(f"Jolt CMake source directory was not found: {source_dir}")

    cmake = _tool("cmake")
    build_dir = jolt_build_dir(root, config)
    build_dir.mkdir(parents=True, exist_ok=True)
    canonical = canonical_jolt_path(root, config)
    canonical.unlink(missing_ok=True)

    configure = [
        cmake,
        "-S",
        str(source_dir),
        "-B",
        str(build_dir),
        f"-DCMAKE_BUILD_TYPE={config}",
        "-DJPH_USE_DX12=OFF",
        "-DJPH_USE_VK=OFF",
        "-DJPH_USE_CPU_COMPUTE=OFF",
        "-DCPP_EXCEPTIONS_ENABLED=ON",
        "-DTARGET_UNIT_TESTS=OFF",
        "-DTARGET_HELLO_WORLD=OFF",
        "-DTARGET_PERFORMANCE_TEST=OFF",
        "-DTARGET_JOLT_CONSUMER=ON",
        "-DTARGET_SAMPLES=OFF",
        "-DTARGET_VIEWER=OFF",
    ]
    # The WSL Conda environment supplies Ninja. Reuse an existing generator if
    # the build tree was already configured; otherwise select Ninja explicitly
    # so the Linux setup does not depend on a system make package.
    if os.name != "nt" and not (build_dir / "CMakeCache.txt").exists():
        configure.extend(("-G", "Ninja"))
    run_checked(configure, root=root, label="configure JoltConsumer")

    build = [cmake, "--build", str(build_dir), "--target", "JoltConsumer", "--config", config, "--parallel"]
    if jobs is not None:
        build.append(str(jobs))
    run_checked(build, root=root, label="build JoltConsumer")

    built = next((path for path in _jolt_candidates(root, config) if path.is_file()), None)
    if built is None:
        expected = ", ".join(str(path) for path in _jolt_candidates(root, config))
        raise DevError(f"JoltConsumer was not produced; checked: {expected}")
    if built.resolve() != canonical.resolve():
        canonical.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(built, canonical)
    print(f"[dev] JoltConsumer: {canonical}")
    return canonical


def _first_party_python_sources(root: Path) -> list[Path]:
    sources = list(root.glob("*.py"))
    sources.extend((root / "scripts").glob("*.py"))
    for package in ("cde2_operator", "cde2_gmat_bridge"):
        package_dir = root / package
        if package_dir.is_dir():
            sources.extend(package_dir.rglob("*.py"))
    return sorted(set(path.resolve() for path in sources if path.is_file()))


def _dev_env(root: Path, config: str) -> dict[str, str]:
    env = os.environ.copy()
    pycache = root / "temp" / "pycache"
    pycache.mkdir(parents=True, exist_ok=True)
    env["PYTHONPYCACHEPREFIX"] = str(pycache)
    consumer = canonical_jolt_path(root, config)
    if consumer.is_file():
        env["CDE2_JOLT_CONSUMER"] = str(consumer)
    else:
        env.pop("CDE2_JOLT_CONSUMER", None)
    return env


def compile_python(root: Path, config: str) -> None:
    sources = _first_party_python_sources(root)
    if not sources:
        raise DevError(f"no first-party Python sources were found under {root}")
    run_checked(
        [sys.executable, "-m", "py_compile", *(str(path) for path in sources)],
        root=root,
        label="compile first-party Python",
        env=_dev_env(root, config),
    )


def bootstrap_python(root: Path) -> None:
    """Build vendored REBOUND before REBOUNDx inside the active Conda env."""
    conda_name = os.environ.get("CONDA_DEFAULT_ENV", "")
    if conda_name != WSL_ENV_NAME:
        raise DevError(f"activate the {WSL_ENV_NAME!r} Conda environment before bootstrapping native Python packages")
    run_checked(
        [sys.executable, "-m", "pip", "install", "--no-deps", "--editable", str(root / "rebound-main")],
        root=root,
        label="install vendored REBOUND",
    )
    run_checked(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-build-isolation",
            "--editable",
            str(root / "reboundx-main"),
        ],
        root=root,
        label="install vendored REBOUNDx",
    )


def frontend_check(root: Path) -> None:
    run_checked([_npm(), "--prefix", str(root), "run", "check"], root=root, label="frontend check")


def build_frontend(root: Path) -> None:
    run_checked([_npm(), "--prefix", str(root), "run", "build"], root=root, label="frontend production build")


def frontend_test(root: Path) -> None:
    run_checked(
        [_npm(), "--prefix", str(root), "run", "test:frontend"],
        root=root,
        label="frontend Playwright tests",
    )


def run_python_test(root: Path, path: Path, config: str) -> None:
    run_checked(
        [sys.executable, str(path)],
        root=root,
        label=path.name,
        env=_dev_env(root, config),
    )


def command_check(root: Path, config: str) -> None:
    compile_python(root, config)
    frontend_check(root)
    run_python_test(root, root / "test_build_configuration.py", config)


def _discovered_tests(root: Path) -> list[Path]:
    paths: set[Path] = set()
    for pattern in DISCOVERED_TEST_PATTERNS:
        paths.update(path for path in root.glob(pattern) if path.is_file())
    return sorted(paths)


def command_test(root: Path, config: str, full: bool) -> None:
    command_check(root, config)
    frontend_test(root)
    for name in QUICK_TESTS:
        run_python_test(root, root / name, config)
    for path in _discovered_tests(root):
        run_python_test(root, path, config)

    if full:
        consumer = canonical_jolt_path(root, config)
        if consumer.is_file():
            run_python_test(root, root / "test_e2e_tcp.py", config)
        else:
            print(f"[dev] SKIP test_e2e_tcp.py: build JoltConsumer first ({consumer})")
    print("[dev] tests completed")


def run_jolt(root: Path, config: str, arguments: Sequence[str]) -> None:
    consumer = canonical_jolt_path(root, config)
    if not consumer.is_file():
        raise DevError(f"JoltConsumer was not found: {consumer}; run build-jolt first")
    forwarded = list(arguments)
    if forwarded[:1] == ["--"]:
        forwarded.pop(0)
    run_checked([str(consumer), *forwarded], root=root, label="run JoltConsumer")


@dataclass(frozen=True, slots=True)
class DoctorResult:
    level: str
    subject: str
    detail: str


def _command_version(name: str, arguments: Sequence[str]) -> tuple[str | None, str, int]:
    executable = shutil.which(name)
    if executable is None:
        return None, "not found on PATH", 127
    completed = subprocess.run(
        [executable, *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    first_line = completed.stdout.strip().splitlines()
    detail = first_line[0] if first_line else f"exit {completed.returncode}"
    return executable, detail, completed.returncode


def _is_wsl() -> bool:
    if platform.system() != "Linux":
        return False
    release = platform.release().lower()
    try:
        version = Path("/proc/version").read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        version = ""
    return "microsoft" in release or "microsoft" in version or "WSL_INTEROP" in os.environ


def _filesystem_type(path: Path) -> str:
    findmnt = shutil.which("findmnt")
    if findmnt is None:
        return "unknown"
    completed = subprocess.run(
        [findmnt, "-T", str(path), "-n", "-o", "FSTYPE"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    lines = completed.stdout.strip().splitlines()
    return lines[0] if lines else "unknown"


def doctor(root: Path, profile: str = "wsl") -> int:
    results: list[DoctorResult] = []

    def result(ok: bool, subject: str, success: str, failure: str, *, warning: bool = False) -> None:
        level = "PASS" if ok else ("WARN" if warning else "FAIL")
        results.append(DoctorResult(level, subject, success if ok else failure))

    if profile != "wsl":
        raise DevError(f"unsupported doctor profile: {profile}")
    result(_is_wsl(), "WSL", platform.release(), "this primary environment must run under WSL2")
    fs_type = _filesystem_type(root)
    native_fs = fs_type not in {"9p", "drvfs", "fuseblk"} and not str(root).startswith("/mnt/")
    result(native_fs, "workspace filesystem", fs_type, f"{root} is on {fs_type}; clone under the WSL home filesystem")

    conda_prefix = os.environ.get("CONDA_PREFIX", "")
    conda_name = os.environ.get("CONDA_DEFAULT_ENV", "") or (Path(conda_prefix).name if conda_prefix else "")
    result(bool(conda_prefix), "Conda activation", conda_prefix, "CONDA_PREFIX is not set; activate cde2-wsl")
    result(conda_name == WSL_ENV_NAME, "Conda environment", conda_name, f"expected active environment {WSL_ENV_NAME!r}, got {conda_name or 'none'!r}")
    active_python = bool(conda_prefix) and Path(sys.prefix).resolve() == Path(conda_prefix).resolve()
    result(active_python, "Conda Python", sys.executable, f"{sys.executable} is not from the active Conda prefix")
    result(sys.version_info[:2] == (3, 11), "Python", platform.python_version(), f"expected Python 3.11, got {platform.python_version()}")

    temp_dir = os.environ.get("TMPDIR") or os.environ.get("TEMP") or os.environ.get("TMP") or ""
    native_temp = bool(temp_dir) and not temp_dir.startswith("/mnt/")
    result(native_temp, "native temporary directory", temp_dir, f"temporary files would use drvfs or an unset path: {temp_dir or 'unset'}")

    tool_checks = (
        ("node", ("--version",)),
        ("npm", ("--version",)),
        ("cmake", ("--version",)),
        ("ninja", ("--version",)),
        ("git", ("--version",)),
    )
    for name, arguments in tool_checks:
        executable, detail, returncode = _command_version(name, arguments)
        valid = executable is not None and returncode == 0
        if name == "node" and valid:
            valid = detail.lstrip("v").split(".", 1)[0] == "24"
        if name in {"node", "npm", "cmake", "ninja"} and valid and conda_prefix:
            valid = Path(executable).resolve().is_relative_to(Path(conda_prefix).resolve())
        failure = detail if name != "node" else f"expected Node 24, got {detail}"
        if executable is not None and returncode == 0 and not valid and name != "node":
            failure = f"{executable} is not provided by the active Conda environment"
        result(valid, name, f"{detail} ({executable})", failure)

    compiler_path = os.environ.get("CXX", "")
    if compiler_path and not Path(compiler_path).is_file():
        compiler_path = shutil.which(compiler_path) or ""
    if not compiler_path:
        compiler_path = next((shutil.which(name) for name in ("c++", "g++", "clang++") if shutil.which(name)), "")
    compiler_valid = bool(compiler_path)
    if compiler_valid and conda_prefix:
        compiler_valid = Path(compiler_path).resolve().is_relative_to(Path(conda_prefix).resolve())
    result(compiler_valid, "C++ compiler", compiler_path, "no compiler from the active Conda environment was found")

    for module in ("aiohttp", "numpy", "pytest", "rebound", "reboundx", "spiceypy"):
        installed = importlib.util.find_spec(module) is not None
        result(installed, f"Python module {module}", "importable", "not importable")

    for relative in ("environment-wsl.yml", "package-lock.json", "JoltPhysics-master/Build"):
        path = root / relative
        result(path.exists(), relative, "present", f"missing: {path}")

    node_modules = root / "node_modules"
    result(node_modules.is_dir(), "frontend dependencies", str(node_modules), "run npm ci", warning=True)

    for item in results:
        print(f"[{item.level}] {item.subject}: {item.detail}")
    failures = sum(item.level == "FAIL" for item in results)
    warnings = sum(item.level == "WARN" for item in results)
    print(f"[doctor] {len(results) - failures - warnings} passed, {warnings} warnings, {failures} failures")
    return 1 if failures else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Workspace root; defaults to the parent of scripts/.")
    commands = parser.add_subparsers(dest="command", required=True)

    doctor_parser = commands.add_parser("doctor", help="Validate the activated WSL Conda development environment.")
    doctor_parser.add_argument("--profile", choices=("wsl",), default="wsl")

    commands.add_parser(
        "bootstrap-python",
        help="Install vendored REBOUND and then REBOUNDx into the active cde2-wsl environment.",
    )

    build = commands.add_parser("build-jolt", help="Configure and build the platform-native JoltConsumer.")
    build.add_argument("--config", choices=BUILD_CONFIGS, default="Release")
    build.add_argument("--jobs", type=int, default=None)

    check = commands.add_parser("check", help="Compile Python, check the frontend, and run build configuration checks.")
    check.add_argument("--config", choices=BUILD_CONFIGS, default="Release")

    test = commands.add_parser("test", help="Run the cross-platform quick test suite.")
    test.add_argument("--config", choices=BUILD_CONFIGS, default="Release")
    test.add_argument("--full", action="store_true", help="Also run native JoltConsumer end-to-end validation when built.")

    commands.add_parser("build-frontend", help="Refresh the tracked production frontend under static/.")

    run = commands.add_parser("run-jolt", help="Run the canonical platform-native JoltConsumer artifact.")
    run.add_argument("--config", choices=BUILD_CONFIGS, default="Release")
    run.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments forwarded after an optional -- separator.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "doctor":
            return doctor(root, args.profile)
        if args.command == "bootstrap-python":
            bootstrap_python(root)
        elif args.command == "build-jolt":
            build_jolt(root, args.config, args.jobs)
        elif args.command == "check":
            command_check(root, args.config)
        elif args.command == "test":
            command_test(root, args.config, args.full)
        elif args.command == "build-frontend":
            build_frontend(root)
        elif args.command == "run-jolt":
            run_jolt(root, args.config, args.arguments)
        else:  # pragma: no cover - argparse rejects unknown commands.
            raise DevError(f"unknown command: {args.command}")
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"[dev] ERROR: command exited with status {exc.returncode}", file=sys.stderr)
        return exc.returncode or 1
    except (DevError, OSError, subprocess.SubprocessError) as exc:
        print(f"[dev] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
