#!/usr/bin/env python3
"""Debian-WSL developer entry point for the hybrid CDE2 workspace.

The authoritative source and Git checkout live on the Windows filesystem.
Linux commands synchronize portable source into a native-ext4 shadow workspace
before they build, test, package, or run project code.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
if str(DEFAULT_ROOT) not in sys.path:
    sys.path.insert(0, str(DEFAULT_ROOT))
WSL_ENV_NAME = "cde2-wsl"
WSL_STATE_ENV = "CDE2_WSL_STATE_ROOT"
SOURCE_ROOT_ENV = "CDE2_SOURCE_ROOT"
RUNTIME_ROOT_ENV = "CDE2_RUNTIME_ROOT"
SOURCE_REVISION_ENV = "CDE2_SOURCE_REVISION_SNAPSHOT"
DEFAULT_WSL_STATE_ROOT = Path.home() / ".local" / "state" / "cde2_web"
EXPECTED_WSL_SOURCE_ROOT = Path("/mnt/d/Code/cde2_web")
SHARED_WINDOWS_FILESYSTEMS = frozenset(("9p", "drvfs", "fuseblk"))
SOURCE_EXCLUDED_DIRECTORIES = frozenset((
    ".git",
    ".conda",
    ".venv",
    ".worktrees",
    "node_modules",
    "third_party",
    "__pycache__",
))
TEMP_EXCLUDED_DIRECTORIES = frozenset((
    "bin",
    "build",
    "ephemeris-tests",
    "gmat-maneuver",
    "logs",
    "package-stage",
    "operator",
    "pycache",
    "streams",
    "test-output",
    "vite-cache",
))
NATIVE_SOURCE_SUFFIXES = frozenset((
    ".a",
    ".dll",
    ".dylib",
    ".exe",
    ".exp",
    ".idb",
    ".ilk",
    ".lib",
    ".o",
    ".obj",
    ".pdb",
    ".pyc",
    ".pyd",
    ".so",
    ".tlog",
))
MUTABLE_RUNTIME_SEEDS = (
    Path("temp/operator/config-v1.json"),
    Path("temp/operator/config-v2.wsl.json"),
)
SYNC_HASH_LIMIT = 16 * 1024 * 1024
BUILD_CONFIGS = ("Debug", "Release", "Distribution")
QUICK_TESTS = (
    "test_binary_protocol.py",
    "test_time_basis.py",
    "test_runtime_timing.py",
    "test_maneuver_protocol.py",
    "test_maneuver_runtime.py",
    "test_gmat_runtime_setup.py",
    "test_rebound_ephemeris.py",
    "test_source_revision.py",
)
DISCOVERED_TEST_PATTERNS = (
    "test_operator_*.py",
    "test_gmat_bridge_*.py",
)


class DevError(RuntimeError):
    """A user-actionable developer command failure."""


def wsl_state_root() -> Path:
    """Return the native-Linux state root used by the hybrid workspace."""

    raw = os.environ.get(WSL_STATE_ENV, "").strip()
    path = Path(raw).expanduser() if raw else DEFAULT_WSL_STATE_ROOT
    if not path.is_absolute():
        raise DevError(f"{WSL_STATE_ENV} must be an absolute WSL path: {path}")
    return path.resolve()


def wsl_workspace_root() -> Path:
    return wsl_state_root() / "workspace"


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _source_file_allowed(relative: Path) -> bool:
    parts = relative.parts
    if not parts:
        return False
    if any(part in SOURCE_EXCLUDED_DIRECTORIES for part in parts):
        return False
    if parts[0] in {"build", "dist", "out"}:
        return False
    if parts[0] == "temp" and len(parts) > 1 and parts[1] in TEMP_EXCLUDED_DIRECTORIES:
        return False
    if relative.suffix.lower() in NATIVE_SOURCE_SUFFIXES:
        return False
    if relative.name.endswith(".lastbuildstate"):
        return False
    return True


def _source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for directory, names, filenames in os.walk(root):
        current = Path(directory)
        relative_dir = current.relative_to(root)
        names[:] = sorted(
            name
            for name in names
            if _source_file_allowed(relative_dir / name / ".directory-probe")
        )
        for name in sorted(filenames):
            path = current / name
            if not path.is_symlink() and _source_file_allowed(path.relative_to(root)):
                files.append(path)
    return files


def _normalize_sync_metadata(value: object) -> dict[str, int | str] | None:
    if (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(item, int) for item in value)
    ):
        return {"size": value[0], "mtimeNs": value[1]}
    if not isinstance(value, dict):
        return None
    size = value.get("size")
    mtime_ns = value.get("mtimeNs")
    digest = value.get("sha256")
    if not isinstance(size, int) or not isinstance(mtime_ns, int):
        return None
    if digest is not None and (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        return None
    metadata: dict[str, int | str] = {"size": size, "mtimeNs": mtime_ns}
    if digest is not None:
        metadata["sha256"] = digest
    return metadata


def _read_sync_manifest(path: Path) -> tuple[str, dict[str, dict[str, int | str]], str]:
    if not path.exists():
        return "", {}, ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        source = payload.get("source")
        files = payload.get("files")
        revision = payload.get("revision", "")
        if (
            not isinstance(source, str)
            or not isinstance(files, dict)
            or not isinstance(revision, str)
        ):
            raise ValueError("invalid manifest envelope")
        parsed: dict[str, dict[str, int | str]] = {}
        for name, metadata in files.items():
            relative = Path(name)
            normalized = _normalize_sync_metadata(metadata)
            if (
                isinstance(name, str)
                and not relative.is_absolute()
                and ".." not in relative.parts
                and normalized is not None
            ):
                parsed[name] = normalized
            else:
                raise ValueError(f"invalid manifest entry: {name!r}")
        return source, parsed, revision
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise DevError(
            f"the WSL source manifest is invalid: {path}; "
            "use a fresh CDE2_WSL_STATE_ROOT or repair the manifest after reviewing the shadow"
        ) from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sync_metadata(
    source: Path,
    previous: dict[str, int | str] | None,
) -> dict[str, int | str]:
    stat = source.stat()
    metadata: dict[str, int | str] = {"size": stat.st_size, "mtimeNs": stat.st_mtime_ns}
    if stat.st_size <= SYNC_HASH_LIMIT:
        # DrvFS/9p metadata alone is not an authority boundary: an editor,
        # checkout, or restore can replace a file with equal size and mtime.
        # Rehash manageable source files on every sync so the shadow can never
        # inherit a new revision label while retaining old executable content.
        metadata["sha256"] = _sha256(source)
    return metadata


def _destination_matches(destination: Path, metadata: dict[str, int | str]) -> bool:
    if not destination.is_file() or destination.is_symlink():
        return False
    stat = destination.stat()
    if stat.st_size != metadata["size"] or stat.st_mtime_ns != metadata["mtimeNs"]:
        return False
    expected_digest = metadata.get("sha256")
    return not isinstance(expected_digest, str) or _sha256(destination) == expected_digest


def _prune_empty_parents(path: Path, workspace: Path) -> None:
    current = path
    while current != workspace:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


def _ensure_workspace_parent(workspace: Path, relative_parent: Path, *, create: bool) -> bool:
    """Reject shadow path escapes and optionally create real parent directories."""

    if workspace.is_symlink() or not workspace.is_dir():
        raise DevError(f"the WSL shadow workspace is not a real directory: {workspace}")
    current = workspace
    for part in relative_parent.parts:
        if part in ("", "."):
            continue
        current = current / part
        if current.is_symlink():
            raise DevError(f"managed WSL shadow path contains a symbolic-link parent: {current}")
        if current.exists():
            if not current.is_dir():
                raise DevError(f"managed WSL shadow parent is not a directory: {current}")
        elif create:
            current.mkdir()
        else:
            return False
    return True


def _atomic_copy_source(source: Path, destination: Path) -> None:
    """Replace a managed leaf without ever following a destination symlink."""

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".cde2-sync-",
        dir=destination.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        shutil.copy2(source, temporary, follow_symlinks=False)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _seed_mutable_runtime_files(source_root: Path, workspace: Path) -> int:
    seeded = 0
    for relative in MUTABLE_RUNTIME_SEEDS:
        source = source_root / relative
        destination = workspace / relative
        _ensure_workspace_parent(workspace, relative.parent, create=True)
        if destination.is_symlink():
            raise DevError(f"mutable WSL runtime seed cannot be a symbolic link: {destination}")
        if source.is_file() and not destination.exists():
            _atomic_copy_source(source, destination)
            seeded += 1
    return seeded


@contextmanager
def _wsl_sync_lock(state_root: Path):
    """Serialize shadow updates across independent Windows/WSL launchers."""

    try:
        import fcntl
    except ImportError as exc:  # pragma: no cover - guarded by WSL entry points
        raise DevError("the WSL shadow sync lock requires Linux fcntl support") from exc

    state_root.mkdir(parents=True, exist_ok=True)
    lock_path = state_root / "sync.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def sync_wsl_workspace(
    source_root: Path,
    state_root: Path | None = None,
    *,
    source_revision: str = "",
    _lock_held: bool = False,
) -> Path:
    """Incrementally mirror portable source into the native WSL state tree.

    The manifest records only files copied from the Windows source tree.  This
    lets later syncs remove deleted source files without deleting Linux-only
    dependencies and build products that share the shadow workspace.
    """

    source_root = source_root.resolve()
    state_root = (state_root or wsl_state_root()).resolve()
    if _is_relative_to(state_root, source_root) or _is_relative_to(source_root, state_root):
        raise DevError("the WSL state root and Windows source root must not contain one another")
    state_root.mkdir(parents=True, exist_ok=True)
    if not _lock_held:
        with _wsl_sync_lock(state_root):
            return sync_wsl_workspace(
                source_root,
                state_root,
                source_revision=source_revision,
                _lock_held=True,
            )
    workspace = state_root / "workspace"
    if workspace.is_symlink():
        raise DevError(f"the WSL shadow workspace cannot be a symbolic link: {workspace}")
    workspace.mkdir(parents=True, exist_ok=True)
    if not workspace.is_dir():
        raise DevError(f"the WSL shadow workspace is not a directory: {workspace}")
    manifest_path = state_root / "source-manifest.json"
    old_source, old_files, old_revision = _read_sync_manifest(manifest_path)
    if old_source and old_source != str(source_root):
        raise DevError(
            f"the WSL shadow belongs to a different source root: {old_source}; "
            f"refusing to merge it with {source_root}"
        )

    # Operator configuration is a source seed, then WSL-owned mutable state.
    # Preserve it when upgrading a manifest that previously managed the files.
    for relative in MUTABLE_RUNTIME_SEEDS:
        old_files.pop(relative.as_posix(), None)

    sources = _source_files(source_root)
    new_files: dict[str, dict[str, int | str]] = {}
    source_by_key: dict[str, Path] = {}
    for source in sources:
        relative = source.relative_to(source_root)
        key = relative.as_posix()
        new_files[key] = _sync_metadata(source, old_files.get(key))
        source_by_key[key] = source

    removed = 0
    for key in sorted(set(old_files) - set(new_files), key=lambda value: value.count("/"), reverse=True):
        relative = Path(key)
        if not _ensure_workspace_parent(workspace, relative.parent, create=False):
            continue
        destination = workspace / relative
        if destination.is_file() or destination.is_symlink():
            destination.unlink()
            _prune_empty_parents(destination.parent, workspace)
            removed += 1
        elif destination.is_dir():
            try:
                destination.rmdir()
            except OSError as exc:
                raise DevError(
                    f"stale managed WSL shadow path became a non-empty directory: {destination}; "
                    "use a fresh CDE2_WSL_STATE_ROOT"
                ) from exc
            _prune_empty_parents(destination.parent, workspace)
            removed += 1

    copied = 0
    unchanged = 0
    repaired = 0
    for key, source in source_by_key.items():
        relative = Path(key)
        metadata = new_files[key]
        destination = workspace / relative
        _ensure_workspace_parent(workspace, relative.parent, create=True)
        if old_files.get(key) == metadata and _destination_matches(destination, metadata):
            unchanged += 1
            continue
        if destination.is_dir() and not destination.is_symlink():
            try:
                destination.rmdir()
            except OSError as exc:
                raise DevError(
                    f"managed source changed from a directory to a file but the shadow directory "
                    f"is not empty: {destination}; use a fresh CDE2_WSL_STATE_ROOT"
                ) from exc
        _atomic_copy_source(source, destination)
        copied += 1
        if old_files.get(key) == metadata:
            repaired += 1

    seeded = _seed_mutable_runtime_files(source_root, workspace)

    temporary = manifest_path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "source": str(source_root),
                "revision": source_revision or old_revision,
                "files": new_files,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, manifest_path)
    print(
        f"[dev] WSL shadow workspace: {workspace} "
        f"({copied} copied, {unchanged} unchanged, {removed} removed, "
        f"{repaired} repaired, {seeded} seeded)",
        flush=True,
    )
    return workspace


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
    # ``_require_wsl_toolchain`` has already constrained PATH to the active
    # Linux Conda prefix before any public command reaches this helper.
    return _tool("npm")


def canonical_jolt_path(root: Path, config: str) -> Path:
    return root / "temp" / "bin" / "linux" / config / "JoltConsumer"


def jolt_build_dir(root: Path, config: str) -> Path:
    return root / "temp" / "build" / "linux" / "jolt-consumer" / config


def _jolt_candidates(root: Path, config: str) -> tuple[Path, ...]:
    build_dir = jolt_build_dir(root, config)
    candidates = (
        build_dir / config / "JoltConsumer",
        build_dir / "JoltConsumer",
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
    if not (build_dir / "CMakeCache.txt").exists():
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


def bootstrap_frontend(root: Path) -> None:
    """Install Linux frontend dependencies and Chromium in the ext4 shadow."""

    run_checked([_npm(), "--prefix", str(root), "ci"], root=root, label="install frontend dependencies")
    env = os.environ.copy()
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(wsl_state_root() / "playwright")
    run_checked(
        [_tool("npx"), "--prefix", str(root), "playwright", "install", "chromium"],
        root=root,
        label="install Playwright Chromium",
        env=env,
    )


def frontend_check(root: Path) -> None:
    run_checked([_npm(), "--prefix", str(root), "run", "check"], root=root, label="frontend check")


def build_frontend(root: Path) -> None:
    run_checked([_npm(), "--prefix", str(root), "run", "build"], root=root, label="frontend production build")


def export_frontend(root: Path, source_root: Path) -> None:
    """Copy the generated, tracked frontend from ext4 back to Windows source."""

    generated = (root / "static").resolve()
    destination = (source_root / "static").resolve()
    if not generated.is_dir():
        raise DevError(f"frontend build output was not found: {generated}")
    if destination == generated:
        return
    generated_files = {
        path.relative_to(generated).as_posix(): path
        for path in generated.rglob("*")
        if path.is_file()
    }
    destination.mkdir(parents=True, exist_ok=True)
    for path in sorted(destination.rglob("*"), reverse=True):
        if path.is_file() and path.relative_to(destination).as_posix() not in generated_files:
            path.unlink()
    for relative, source in generated_files.items():
        target = destination / Path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for path in sorted(destination.rglob("*"), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
    print(f"[dev] exported frontend assets to Windows source: {destination}", flush=True)


def execute_in_workspace(root: Path, arguments: Sequence[str]) -> None:
    forwarded = list(arguments)
    if forwarded[:1] == ["--"]:
        forwarded.pop(0)
    if not forwarded:
        raise DevError("exec requires a command after --")
    if Path(forwarded[0]).name.casefold() in {"git", "git.exe"}:
        raise DevError(
            "Git operations are Windows-owned; run Git from Windows PowerShell in the authoritative checkout"
        )
    run_checked(forwarded, root=root, label="workspace command")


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


def _native_linux_filesystem(path: Path, fs_type: str | None = None) -> bool:
    resolved = path.resolve()
    detected = fs_type or _filesystem_type(resolved)
    return (
        detected not in SHARED_WINDOWS_FILESYSTEMS
        and detected != "unknown"
        and not str(resolved).startswith("/mnt/")
    )


def _shared_windows_source(path: Path, fs_type: str | None = None) -> bool:
    resolved = path.resolve()
    detected = fs_type or _filesystem_type(resolved)
    return detected in SHARED_WINDOWS_FILESYSTEMS and str(resolved).startswith("/mnt/")


def _windows_git_probe(root: Path) -> tuple[bool, str]:
    executable = shutil.which("git.exe")
    wslpath = shutil.which("wslpath")
    if executable is None or wslpath is None:
        return False, "Windows git.exe or wslpath was not found on the WSL interop PATH"
    try:
        converted = subprocess.run(
            [wslpath, "-w", str(root.resolve())],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        ).stdout.strip()
        completed = subprocess.run(
            [executable, "-C", converted, "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        actual = completed.stdout.strip()
        expected = converted.replace("\\", "/").rstrip("/").casefold()
        valid = actual.replace("\\", "/").rstrip("/").casefold() == expected
        return valid, f"{executable}: {actual or 'no Git root'}"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Windows Git probe failed: {exc}"


def _source_native_artifacts(root: Path) -> list[Path]:
    candidates = [
        root / "node_modules",
        root / ".conda",
        root / ".venv",
        root / ".pytest_cache",
        root / ".mypy_cache",
        root / ".ruff_cache",
        root / "temp" / "bin",
        root / "temp" / "build",
        root / "temp" / "pycache",
        root / "temp" / "test-output",
        root / "temp" / "vite-cache",
    ]
    found = [path for path in candidates if path.exists()]
    native_suffixes = {".a", ".dll", ".dylib", ".exe", ".o", ".pyc", ".pyd", ".so"}
    for directory, names, filenames in os.walk(root):
        current = Path(directory)
        names[:] = [
            name
            for name in names
            if name not in {".git", ".worktrees", "third_party"}
        ]
        for name in tuple(names):
            if name == "__pycache__" or name.endswith(".egg-info"):
                found.append(current / name)
                names.remove(name)
        for name in filenames:
            path = current / name
            if path.suffix.lower() in native_suffixes:
                found.append(path)
    return sorted(set(path.resolve() for path in found))


def _require_wsl_toolchain() -> None:
    if not _is_wsl():
        raise DevError("Linux build, test, package, and runtime commands must run through Debian WSL")
    conda_prefix = os.environ.get("CONDA_PREFIX", "")
    conda_name = os.environ.get("CONDA_DEFAULT_ENV", "") or (Path(conda_prefix).name if conda_prefix else "")
    if not conda_prefix or conda_name != WSL_ENV_NAME:
        raise DevError(f"activate the Anaconda environment {WSL_ENV_NAME!r} before running this command")
    prefix = Path(conda_prefix).resolve()
    if Path(sys.prefix).resolve() != prefix:
        raise DevError(f"Python is not from the active Conda prefix: {sys.executable}")
    for name in ("node", "npm", "cmake", "ninja"):
        executable = shutil.which(name)
        if executable is None or not Path(executable).resolve().is_relative_to(prefix):
            raise DevError(f"{name} must come from the active Linux Conda environment, got {executable or 'not found'}")


def prepare_wsl_workspace(source_root: Path) -> Path:
    source_root = source_root.resolve()
    _require_wsl_toolchain()
    source_fs = _filesystem_type(source_root)
    if source_root != EXPECTED_WSL_SOURCE_ROOT or not _shared_windows_source(source_root, source_fs):
        raise DevError(
            f"the hybrid source checkout must be exactly {EXPECTED_WSL_SOURCE_ROOT} on a Windows mount; "
            f"got {source_root} on {source_fs}"
        )
    state_root = wsl_state_root()
    state_root.mkdir(parents=True, exist_ok=True)
    state_fs = _filesystem_type(state_root)
    if not _native_linux_filesystem(state_root, state_fs):
        raise DevError(
            f"{WSL_STATE_ENV} must be on the native WSL filesystem, got {state_root} on {state_fs}"
        )
    os.environ[WSL_STATE_ENV] = str(state_root)
    os.environ[SOURCE_ROOT_ENV] = str(source_root)
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(state_root / "playwright")

    from source_revision import git_source_revision

    with _wsl_sync_lock(state_root):
        revision_before = git_source_revision(source_root, allow_personal_codex_config=True)
        if not revision_before:
            raise DevError("Windows git.exe could not resolve the authoritative source revision")
        workspace = sync_wsl_workspace(
            source_root,
            state_root,
            source_revision=revision_before,
            _lock_held=True,
        )
        revision_after = git_source_revision(source_root, allow_personal_codex_config=True)
        if revision_after != revision_before:
            raise DevError(
                "the Windows source changed while it was being synchronized; rerun the command "
                f"(before={revision_before or 'missing'}, after={revision_after or 'missing'})"
            )
    os.environ[RUNTIME_ROOT_ENV] = str(workspace)
    os.environ[SOURCE_REVISION_ENV] = revision_before
    return workspace


def doctor(root: Path, profile: str = "wsl") -> int:
    results: list[DoctorResult] = []

    def result(ok: bool, subject: str, success: str, failure: str, *, warning: bool = False) -> None:
        level = "PASS" if ok else ("WARN" if warning else "FAIL")
        results.append(DoctorResult(level, subject, success if ok else failure))

    if profile != "wsl":
        raise DevError(f"unsupported doctor profile: {profile}")
    result(_is_wsl(), "WSL", platform.release(), "this primary environment must run under WSL2")
    fs_type = _filesystem_type(root)
    shared_source = root == EXPECTED_WSL_SOURCE_ROOT and _shared_windows_source(root, fs_type)
    result(
        shared_source,
        "Windows source workspace",
        f"{root} ({fs_type})",
        f"expected {EXPECTED_WSL_SOURCE_ROOT} on a Windows mount, got {root} on {fs_type}",
    )

    try:
        state_root = wsl_state_root()
        state_root.mkdir(parents=True, exist_ok=True)
        state_fs = _filesystem_type(state_root)
        state_native = _native_linux_filesystem(state_root, state_fs)
        state_separate = not _is_relative_to(state_root, root) and not _is_relative_to(root, state_root)
    except (DevError, OSError) as exc:
        state_root = Path("<invalid>")
        state_fs = "unknown"
        state_native = False
        state_separate = False
        state_error = str(exc)
    else:
        state_error = f"{state_root} is on {state_fs}; use an ext4 path under the WSL home directory"
    result(state_native, "native WSL state root", f"{state_root} ({state_fs})", state_error)
    result(
        state_separate,
        "source/state separation",
        f"source={root}; state={state_root}",
        "the Windows source and native WSL state roots must not contain one another",
    )
    runtime_workspace = state_root / "workspace"

    windows_git_ok, windows_git_detail = _windows_git_probe(root)
    result(
        windows_git_ok,
        "Windows Git authority",
        windows_git_detail,
        windows_git_detail,
    )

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

    module_specs: dict[str, importlib.machinery.ModuleSpec | None] = {}
    for module in ("aiohttp", "numpy", "pytest", "rebound", "reboundx", "spiceypy"):
        spec = importlib.util.find_spec(module)
        module_specs[module] = spec
        result(spec is not None, f"Python module {module}", "importable", "not importable")

    vendored_locations = {
        "rebound": runtime_workspace / "rebound-main" / "rebound",
        "reboundx": runtime_workspace / "reboundx-main" / "reboundx",
    }
    for module, expected in vendored_locations.items():
        spec = module_specs[module]
        origin = Path(spec.origin).resolve() if spec is not None and spec.origin else None
        valid = origin is not None and _is_relative_to(origin, expected.resolve())
        result(
            valid,
            f"Python module {module} source",
            str(origin or "unknown"),
            f"run bootstrap-python so {module} loads from the ext4 shadow under {expected}",
        )

    for relative in ("environment-wsl.yml", "package-lock.json", "JoltPhysics-master/Build"):
        path = root / relative
        result(path.exists(), relative, "present", f"missing: {path}")

    source_native_artifacts = _source_native_artifacts(root)
    result(
        not source_native_artifacts,
        "clean shared source",
        "no Linux dependencies, virtual environments, native binaries, or build caches",
        "remove shared-tree native state: " + ", ".join(str(path) for path in source_native_artifacts[:8]),
    )

    result(
        runtime_workspace.is_dir(),
        "WSL shadow workspace",
        str(runtime_workspace),
        "run a dev command once to create the ext4 shadow workspace",
        warning=True,
    )
    node_modules = runtime_workspace / "node_modules"
    result(
        node_modules.is_dir(),
        "Linux frontend dependencies",
        str(node_modules),
        "run python scripts/dev.py bootstrap-frontend",
        warning=True,
    )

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
        help="Install vendored REBOUND and REBOUNDx from the ext4 shadow workspace.",
    )
    commands.add_parser(
        "bootstrap-frontend",
        help="Install Linux node_modules into the ext4 shadow workspace with npm ci.",
    )

    build = commands.add_parser("build-jolt", help="Configure and build Linux JoltConsumer in the ext4 shadow workspace.")
    build.add_argument("--config", choices=BUILD_CONFIGS, default="Release")
    build.add_argument("--jobs", type=int, default=None)

    check = commands.add_parser("check", help="Compile Python, check the frontend, and run build configuration checks.")
    check.add_argument("--config", choices=BUILD_CONFIGS, default="Release")

    test = commands.add_parser("test", help="Run the cross-platform quick test suite.")
    test.add_argument("--config", choices=BUILD_CONFIGS, default="Release")
    test.add_argument("--full", action="store_true", help="Also run native JoltConsumer end-to-end validation when built.")

    commands.add_parser("build-frontend", help="Refresh the tracked production frontend under static/.")

    run = commands.add_parser("run-jolt", help="Run the canonical Linux JoltConsumer artifact.")
    run.add_argument("--config", choices=BUILD_CONFIGS, default="Release")
    run.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments forwarded after an optional -- separator.")
    execute = commands.add_parser(
        "exec",
        help="Run an approved Linux command from the synchronized ext4 shadow workspace.",
    )
    execute.add_argument("arguments", nargs=argparse.REMAINDER, help="Command and arguments after an optional -- separator.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    source_root = args.root.resolve()
    try:
        runtime_value = os.environ.get(RUNTIME_ROOT_ENV, "").strip()
        source_value = os.environ.get(SOURCE_ROOT_ENV, "").strip()
        if runtime_value and source_value:
            runtime_root = Path(runtime_value).expanduser().resolve()
            if source_root == runtime_root:
                source_root = Path(source_value).expanduser().resolve()
        if args.command == "doctor":
            return doctor(source_root, args.profile)
        root = prepare_wsl_workspace(source_root)
        if args.command == "bootstrap-python":
            bootstrap_python(root)
        elif args.command == "bootstrap-frontend":
            bootstrap_frontend(root)
        elif args.command == "build-jolt":
            build_jolt(root, args.config, args.jobs)
        elif args.command == "check":
            command_check(root, args.config)
        elif args.command == "test":
            command_test(root, args.config, args.full)
        elif args.command == "build-frontend":
            build_frontend(root)
            export_frontend(root, source_root)
        elif args.command == "run-jolt":
            run_jolt(root, args.config, args.arguments)
        elif args.command == "exec":
            execute_in_workspace(root, args.arguments)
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
