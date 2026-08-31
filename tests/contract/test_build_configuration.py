#!/usr/bin/env python3
"""Contract checks for the portable source/build/installed-runtime boundary.

These checks deliberately describe the supported post-layout-migration
surface. Compatibility wrappers, repository-local runtime dependencies and
tracked frontend build output are not part of that surface.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _find_repository_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "pyproject.toml").is_file() and (candidate / "src" / "cde2").is_dir():
            return candidate
    raise RuntimeError("could not locate the CDE2 repository root")


ROOT = _find_repository_root()
SOURCE_ROOT = Path(os.environ.get("CDE2_SOURCE_ROOT", str(ROOT))).resolve()
for import_root in (ROOT, ROOT / "src"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

from tools.build import dev, source_digest
from tools.release import package_source
from tools.runtime import install_payload


WINDOWS_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
PUBLIC_COMMANDS = ("doctor", "build", "test", "start", "stop", "package", "version")
BUILD_ENTRY_FILES = (
    ROOT / "cde2.ps1",
    ROOT / "pyproject.toml",
    ROOT / "config" / "environments" / "environment-wsl.yml",
    ROOT / "config" / "environments" / "environment-gmat-worker.yml",
    ROOT / "tools" / "build" / "dev.py",
    ROOT / "tools" / "build" / "source_digest.py",
    ROOT / "tools" / "wsl" / "run.ps1",
    ROOT / "tools" / "wsl" / "dev.sh",
    ROOT / "tools" / "runtime" / "install_payload.py",
    ROOT / "tools" / "runtime" / "cde2-runtime.ps1",
    ROOT / "tools" / "runtime" / "run.ps1",
    ROOT / "tools" / "runtime" / "runtime.sh",
    ROOT / "tools" / "release" / "package_source.py",
    ROOT / "tools" / "release" / "env.sh",
    ROOT / "tools" / "gmat" / "gmat_worker.ps1",
    ROOT / "tools" / "gmat" / "gmat_worker.py",
    ROOT / "src" / "frontend" / "vite.config.ts",
    ROOT / "src" / "frontend" / "playwright.config.ts",
)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _powershell_executables() -> list[str]:
    """Return distinct native PowerShell hosts for temporary-fixture probes."""
    if os.name != "nt":
        return []
    executables: list[str] = []
    seen: set[str] = set()
    for name in ("powershell.exe", "pwsh.exe", "pwsh"):
        executable = shutil.which(name)
        if executable is None:
            continue
        key = str(Path(executable).resolve()).casefold()
        if key not in seen:
            seen.add(key)
            executables.append(executable)
    return executables


def _powershell_executable() -> str | None:
    executables = _powershell_executables()
    return executables[0] if executables else None


def _run_powershell(
    script: Path,
    *arguments: str,
    executable: str | None = None,
) -> subprocess.CompletedProcess[str]:
    selected_executable = executable or _powershell_executable()
    if selected_executable is None:
        raise RuntimeError("native PowerShell is unavailable")
    command = [selected_executable, "-NoLogo", "-NoProfile"]
    if Path(selected_executable).name.casefold() == "powershell.exe":
        command.extend(("-ExecutionPolicy", "Bypass"))
    command.extend(("-File", str(script), *map(str, arguments)))
    child_env = os.environ.copy()
    if Path(selected_executable).name.casefold() == "powershell.exe":
        # The bundled test Python can inherit a plugin module directory that
        # shadows the inbox Microsoft.PowerShell.Utility module. Exercise the
        # repository scripts against the canonical Windows PowerShell module
        # set so Get-FileHash resolves exactly as it does from cde2.ps1.
        system_root = child_env.get("SystemRoot", r"C:\Windows")
        child_env["PSModulePath"] = str(
            Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules"
        )
    return subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=child_env,
    )


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_installed_runtime_fixture(base: Path) -> tuple[Path, Path, Path]:
    """Create a minimal valid external dispatcher/launcher installation."""

    install_root = base / "CDE2 Runtime"
    runtime_digest = "a" * 64
    binding_digest = "b" * 64
    installation = install_root / "installations" / "Release" / runtime_digest / binding_digest
    launcher = installation / "launcher" / "run.ps1"
    launcher.parent.mkdir(parents=True)
    dispatcher = install_root / "cde2-runtime.ps1"
    shutil.copy2(ROOT / "tools" / "runtime" / "cde2-runtime.ps1", dispatcher)
    shutil.copy2(ROOT / "tools" / "runtime" / "run.ps1", launcher)

    record_path = installation / "installation.json"
    record = {
        "schema": "cde2.windows-installation.v1",
        "bindingDigest": binding_digest,
        "runtimeDigest": runtime_digest,
        "runtimeInputDigest": "c" * 64,
        "sourceDigest": "d" * 64,
        "config": "Release",
        "createdUtc": "2026-01-01T00:00:00Z",
        "dataRoot": str(base / "data"),
        "tempRoot": str(base / "temp"),
        "ephemerisRoot": str(base / "source" / "third_party" / "ephemeris"),
        "wsl": {
            "distro": "contract-distro",
            "user": "contract-user",
            "payloadRoot": "/opt/cde2/payload",
            "stateRoot": "/tmp/cde2-contract-state",
            "condaBase": "/opt/conda",
            "condaPrefix": "/opt/conda/envs/cde2-wsl",
        },
        "gmat": {
            "workerDigest": runtime_digest,
            "payloadDigest": "e" * 64,
            "workerDirectory": str(base / "worker"),
            "workerManifestSha256": "f" * 64,
        },
    }
    record_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    checksums = (
        f"{_file_sha256(record_path)}  installation.json\n"
        f"{_file_sha256(launcher)}  launcher/run.ps1\n"
    )
    (installation / "SHA256SUMS").write_text(checksums, encoding="utf-8", newline="\n")
    current = {
        "schema": "cde2.current-installation.v1",
        "config": "Release",
        "runtimeDigest": runtime_digest,
        "installationRecord": record_path.relative_to(install_root).as_posix(),
        "dispatcherSha256": _file_sha256(dispatcher),
        "updatedUtc": "2026-01-01T00:00:00Z",
    }
    (install_root / "current.json").write_text(
        json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return dispatcher, launcher, record_path


def _test_source_identity(root: Path, *, include_files: bool = False) -> dict[str, object]:
    """Identity provider for synthetic, repeatedly mutated sync fixtures."""

    records: list[dict[str, object]] = []
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda value: value.as_posix().encode("utf-8")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if not dev._source_file_allowed(relative):
            continue
        data = path.read_bytes()
        file_hash = hashlib.sha256(data).hexdigest()
        name = relative.as_posix()
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_hash.encode("ascii"))
        digest.update(b"\0")
        records.append({"path": name, "size": len(data), "sha256": file_hash})
    payload: dict[str, object] = {
        "schema": "cde2.source-identity.v1",
        "kind": "test",
        "contentDigest": digest.hexdigest(),
        "fileCount": len(records),
    }
    if include_files:
        payload["files"] = records
    return payload


def test_root_has_one_public_entry_and_no_tracked_static_output() -> None:
    runner = _read(ROOT / "cde2.ps1")
    check((ROOT / "cde2.ps1").is_file(), "cde2.ps1 is the root public entry")
    for command in PUBLIC_COMMANDS:
        check(f'"{command}"' in runner, f"root runner exposes {command}")
    check("UpdateStatic" not in runner, "root runner has no -UpdateStatic compatibility mode")
    check("build-frontend" not in runner, "root runner has no build-frontend compatibility action")
    check(not (SOURCE_ROOT / "scripts").exists(), "legacy root scripts directory is removed")
    check(not (SOURCE_ROOT / "static").exists(), "generated static directory is not source-owned")
    identity = source_digest.source_identity(SOURCE_ROOT, include_files=True)
    identity_paths = {
        str(record["path"])
        for record in identity.get("files", [])
        if isinstance(record, dict) and isinstance(record.get("path"), str)
    }
    check(
        not any(path == "static" or path.startswith("static/") for path in identity_paths),
        "source identity contains no generated static assets",
    )
    for build_tool in ("tools/build/__init__.py", "tools/build/source_digest.py"):
        check(build_tool in identity_paths, f"source identity includes {build_tool}")
    ignore = _read(SOURCE_ROOT / ".gitignore")
    check("!tools/build/" in ignore and "!tools/build/**" in ignore, "Git build-output rules explicitly re-include source-owned tools/build")
    check("tools/build/" in source_digest.RUNTIME_INCLUDED_PREFIXES, "runtime input identity includes build orchestration tools")
    for legacy in (
        "build_all.ps1",
        "build_jolt_consumer.ps1",
        "run_tests.ps1",
        "setup_gmat_worker.ps1",
        "setup_python_env.ps1",
        "package_source.ps1",
        "start_gmat_bridge.ps1",
    ):
        check(not (ROOT / legacy).exists(), f"legacy root wrapper is absent: {legacy}")


def test_root_runner_rejects_install_data_or_temp_roots_that_overlap_source() -> None:
    runner = _read(ROOT / "cde2.ps1")
    check("function Test-Cde2WindowsPathContains" in runner, "root runner centralizes case-insensitive Windows containment checks")
    check(
        "foreach ($externalRoot in @($InstallRoot, $DataRoot, $TempRoot))" in runner,
        "install, persistent-data, and disposable-temp roots pass through the overlap gate",
    )
    check(
        "Test-Cde2WindowsPathContains -Root $script:Cde2Root -Candidate $externalRoot" in runner
        and "Test-Cde2WindowsPathContains -Root $externalRoot -Candidate $script:Cde2Root" in runner,
        "overlap gate rejects containment in both directions",
    )
    check("must not contain one another" in runner, "overlap failure is explicit and actionable")

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-root-overlap-") as temporary:
        external = Path(temporary)
        inside_install = ROOT / "temp" / f"contract-install-{external.name}"
        inside_data = ROOT / "temp" / f"contract-data-{external.name}"
        inside_temp = ROOT / "temp" / f"contract-cache-{external.name}"
        cases = (
            ("install inside source", ("-InstallRoot", str(inside_install))),
            ("install contains source", ("-InstallRoot", str(ROOT.parent))),
            (
                "data inside source",
                ("-InstallRoot", str(external / "runtime-one"), "-DataRoot", str(inside_data)),
            ),
            (
                "data contains source",
                ("-InstallRoot", str(external / "runtime-two"), "-DataRoot", str(ROOT.parent)),
            ),
            (
                "temp inside source",
                ("-InstallRoot", str(external / "runtime-three"), "-TempRoot", str(inside_temp)),
            ),
            (
                "temp contains source",
                ("-InstallRoot", str(external / "runtime-four"), "-TempRoot", str(ROOT.parent)),
            ),
        )
        for label, arguments in cases:
            result = _run_powershell(ROOT / "cde2.ps1", "version", *arguments)
            detail = result.stdout + result.stderr
            check(result.returncode != 0, f"root runner rejects {label}")
            check("must not contain one another" in detail, f"{label} reports the overlap contract")
        check(not inside_install.exists(), "rejected install root is never created inside source")
        check(not inside_data.exists(), "rejected data root is never created inside source")
        check(not inside_temp.exists(), "rejected temp root is never created inside source")


def test_source_vendor_tests_and_tools_are_classified() -> None:
    required = (
        "src/cde2/dashboard",
        "src/cde2/operator",
        "src/cde2/runtime",
        "src/cde2/streams",
        "src/cde2/gmat_bridge",
        "src/frontend",
        "src/native/jolt_consumer",
        "third_party/jolt",
        "third_party/rebound",
        "third_party/reboundx",
        "third_party/gmat/R2026a.manifest.json",
        "tests/unit",
        "tests/contract",
        "tests/integration",
        "tests/native",
        "tests/windows",
        "tests/frontend",
        "examples/inputs/many_body_100.bin",
        "config/environments/conda-lock-linux-64.txt",
        "config/environments/conda-lock-win-64.txt",
    )
    for relative in required:
        check((ROOT / relative).exists(), f"classified project path exists: {relative}")
    check(not list(ROOT.glob("test_*.py")), "root contains no first-party test modules")
    check(not list(ROOT.glob("*.py")), "root contains no first-party Python runtime modules")


def test_build_entries_have_no_machine_absolute_paths() -> None:
    violations: list[str] = []
    for path in BUILD_ENTRY_FILES:
        check(path.is_file(), f"build/runtime entry exists: {path.relative_to(ROOT)}")
        for line_number, line in enumerate(_read(path).splitlines(), start=1):
            if WINDOWS_ABSOLUTE_PATH.search(line):
                violations.append(f"{path.relative_to(ROOT)}:{line_number}: {line.strip()}")
    check(not violations, "build/runtime entries contain no drive-letter machine paths: " + "; ".join(violations))


def test_wsl_environment_is_reproducible_and_vendored_installs_are_sequential() -> None:
    environment = _read(ROOT / "config" / "environments" / "environment-wsl.yml")
    for value in (
        "name: cde2-wsl", "conda-forge", "nodefaults", "python=3.11",
        "nodejs=24", "cmake>=", "ninja>=", "cxx-compiler", "numpy>=",
        "pip>=", "glib", "nss", "libxkbcommon", "mesalib", "fontconfig",
        "fonts-conda-ecosystem", "TMPDIR: /tmp",
    ):
        check(value in environment, f"WSL environment contains {value}")
    check("requirements.txt" not in environment, "WSL environment does not install a conflicting requirements file")
    check("-e ./" not in environment, "WSL YAML does not combine editable vendored installs")
    driver = _read(ROOT / "tools" / "build" / "dev.py")
    rebound_call = driver.find('root / "third_party" / "rebound"')
    reboundx_call = driver.find('root / "third_party" / "reboundx"')
    check(0 <= rebound_call < reboundx_call, "build driver installs vendored REBOUND before REBOUNDx")
    check((ROOT / "config" / "environments" / "conda-lock-linux-64.txt").is_file(), "linux-64 exact lock exists")
    check((ROOT / "config" / "environments" / "conda-lock-win-64.txt").is_file(), "win-64 exact lock exists")


def test_internal_driver_exposes_only_current_low_level_commands() -> None:
    parser = dev._parser()
    commands = (
        ["doctor"], ["source-digest"], ["bootstrap-python"],
        ["bootstrap-frontend"], ["build"], ["build-jolt"], ["check"],
        ["test", "--quick"], ["test", "--full"], ["verify-build"],
        ["release-gate"], ["start", "--no-browser"], ["run-jolt"],
        ["exec", "--", "python", "-m", "cde2.dashboard"],
    )
    for arguments in commands:
        parsed = parser.parse_args(arguments)
        check(bool(parsed.command), f"internal driver parses {' '.join(arguments)}")
    choices = parser._subparsers._group_actions[0].choices  # type: ignore[attr-defined]
    check("build-frontend" not in choices, "internal driver removed build-frontend")
    driver = _read(ROOT / "tools" / "build" / "dev.py")
    check("UpdateStatic" not in driver, "build driver cannot update tracked static assets")
    check('root / "src" / "frontend"' in driver, "frontend commands are anchored under src/frontend")
    check('root / "src" / "native" / "jolt_consumer"' in driver, "JoltConsumer source is first-party native code")
    check('root / "third_party" / "jolt"' in driver, "Jolt engine source is a third-party dependency")


def test_hybrid_workspace_policy_and_portable_wsl_runner() -> None:
    driver = _read(ROOT / "tools" / "build" / "dev.py")
    for value in (
        'WSL_STATE_ENV = "CDE2_WSL_STATE_ROOT"',
        'WSL_CONDA_BASE_ENV = "CDE2_WSL_CONDA_BASE"',
        'SOURCE_ROOT_ENV = "CDE2_SOURCE_ROOT"',
        'RUNTIME_ROOT_ENV = "CDE2_RUNTIME_ROOT"',
        'RELEASE_IDENTITY_FILE = "CDE2_RELEASE.json"',
        "default_wsl_state_root", "_source_path_key", "WINDOWS_LOCAL_PATH",
        "sync_wsl_workspace", "_wsl_sync_lock", "prepare_wsl_workspace",
        "_windows_git_probe",
    ):
        check(value in driver, f"hybrid driver retains {value}")
    check(
        "fcntl.LOCK_EX" in driver and "fcntl.LOCK_UN" in driver and 'state_root / "sync.lock"' in driver,
        "WSL synchronization is serialized by a native filesystem lock",
    )
    for allowed in (
        "src/cde2/dashboard/server.py", "src/frontend/src/App.vue",
        "src/native/jolt_consumer/JoltConsumer.cpp", "third_party/rebound/setup.py",
        "examples/inputs/many_body_100.bin", "config/environments/environment-wsl.yml",
    ):
        check(dev._source_file_allowed(Path(allowed)), f"shadow sync accepts source path {allowed}")
    for blocked in (
        ".claude/settings.local.json", ".codex/config.toml", ".vscode/settings.json",
        "node_modules/pkg/index.js", ".venv/bin/python", "temp/build/linux/native.o",
        "temp/test-output/result.json", "third_party/rebound/librebound.so",
        "src/native/jolt_consumer/JoltConsumer.exe",
    ):
        check(not dev._source_file_allowed(Path(blocked)), f"shadow sync rejects generated/private path {blocked}")
    check(dev._native_linux_filesystem(Path("/native/state"), "ext4"), "native state accepts Linux filesystem types")
    check(not dev._native_linux_filesystem(Path("/custom/windows"), "9p"), "native state rejects Windows shared filesystems")

    wrapper = _read(ROOT / "tools" / "wsl" / "run.ps1")
    shell = _read(ROOT / "tools" / "wsl" / "dev.sh")
    for value in ("CDE2_WSL_DISTRO", "CDE2_WSL_USER", "CDE2_WSL_STATE_ROOT", "CDE2_WSL_INSTALL_ROOT", "CDE2_WSL_CONDA_BASE"):
        check(value in wrapper, f"WSL runner supports {value}")
    check('"-d", "Debian"' not in wrapper and '"-u", "codexdev"' not in wrapper, "WSL runner pins no distro or user")
    check('"wslpath", "-a", "-u"' in wrapper, "selected WSL instance translates the Windows clone path")
    check("ToBase64String" in wrapper and "$EncodedArguments" in wrapper, "PowerShell preserves Unicode/space argv")
    check("set -euo pipefail" in shell and "base64 --decode" in shell, "Bash validates encoded arguments")
    check('export PATH="$workspace/tools/wsl/bin:$linux_path"' in shell, "WSL process installs the Git guard before tools")
    check("environment_free" in shell and "command -v python3" in shell, "doctor works without the project Conda environment")
    check("/home/codexdev" not in shell, "WSL shell pins no user home")
    guard = _read(ROOT / "tools" / "wsl" / "bin" / "git")
    check("exit 64" in guard and "blocked in WSL" in guard, "Linux Git remains fail-closed")


def test_nested_driver_maps_shadow_back_to_windows_source() -> None:
    source_root = ROOT / "source-authority-fixture"
    runtime_root = ROOT / "native-state-fixture" / "workspace"
    captured: list[Path] = []
    old_source = os.environ.get(dev.SOURCE_ROOT_ENV)
    old_runtime = os.environ.get(dev.RUNTIME_ROOT_ENV)
    old_prepare = dev.prepare_wsl_workspace
    old_build = dev.build_jolt
    try:
        os.environ[dev.SOURCE_ROOT_ENV] = str(source_root)
        os.environ[dev.RUNTIME_ROOT_ENV] = str(runtime_root)
        dev.prepare_wsl_workspace = lambda root: dev.PreparedWorkspace(
            captured.append(root) or runtime_root,
            {},
        )
        dev.build_jolt = lambda root, config, jobs: runtime_root / "JoltConsumer"
        check(dev.main(["--root", str(runtime_root), "build-jolt", "--config", "Release"]) == 0, "nested build-jolt succeeds")
        check(captured == [source_root.resolve()], "nested command maps the shadow to Windows source authority")
    finally:
        dev.prepare_wsl_workspace = old_prepare
        dev.build_jolt = old_build
        for name, value in ((dev.SOURCE_ROOT_ENV, old_source), (dev.RUNTIME_ROOT_ENV, old_runtime)):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_checkout_specific_state_and_external_install_roots() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-state-") as temporary:
        base = Path(temporary)
        first = base / "clone one"
        second = base / "克隆二"
        first.mkdir()
        second.mkdir()
        old_state = os.environ.pop(dev.WSL_STATE_ENV, None)
        old_data = os.environ.get("XDG_DATA_HOME")
        old_xdg = os.environ.get("XDG_STATE_HOME")
        old_install = os.environ.pop("CDE2_WSL_INSTALL_ROOT", None)
        try:
            os.environ["XDG_STATE_HOME"] = str(base / "xdg state")
            os.environ["XDG_DATA_HOME"] = str(base / "xdg data")
            first_state = dev.default_wsl_state_root(first)
            second_state = dev.default_wsl_state_root(second)
            check(first_state != second_state, "different clones receive different mutable state roots")
            check(first_state.parent == base / "xdg state" / "cde2_web", "mutable state is under XDG state")
            check(dev.wsl_install_root() == (base / "xdg data" / "cde2" / "installations").resolve(), "immutable payloads are under XDG data")
            check(not dev._is_relative_to(dev.wsl_install_root(), first), "immutable payload root is outside editable source")
        finally:
            for name, value in (
                (dev.WSL_STATE_ENV, old_state), ("XDG_DATA_HOME", old_data),
                ("XDG_STATE_HOME", old_xdg), ("CDE2_WSL_INSTALL_ROOT", old_install),
            ):
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


def test_legacy_operator_config_is_copied_once_for_matching_source() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-legacy-operator-") as temporary:
        base = Path(temporary)
        source = base / "source"
        source.mkdir()
        xdg = base / "xdg"
        legacy = xdg / "cde2_web"
        legacy_config = legacy / "workspace" / "temp" / "operator" / "config-v2.wsl.json"
        legacy_config.parent.mkdir(parents=True)
        legacy_config.write_text('{"schemaVersion":2,"user":"legacy"}\n', encoding="utf-8")
        (legacy / "source-manifest.json").write_text(
            json.dumps({"source": str(source), "revision": "old", "files": {}}), encoding="utf-8"
        )
        state = legacy / "checkout-hash"
        workspace = state / "workspace"
        workspace.mkdir(parents=True)
        previous_xdg = os.environ.get("XDG_STATE_HOME")
        try:
            os.environ["XDG_STATE_HOME"] = str(xdg)
            dev._migrate_legacy_operator_config_once(source, state, workspace)
            migrated = workspace / "temp" / "operator" / "config-v2.wsl.json"
            check(migrated.read_bytes() == legacy_config.read_bytes(), "matching legacy Operator state is copied once")
            legacy_config.write_text('{"changed":true}\n', encoding="utf-8")
            dev._migrate_legacy_operator_config_once(source, state, workspace)
            check('"user":"legacy"' in migrated.read_text(encoding="utf-8"), "legacy migration never overwrites mutable state")
        finally:
            if previous_xdg is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = previous_xdg


def test_shadow_sync_is_authoritative_and_fail_closed() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-sync-") as temporary:
        base = Path(temporary)
        source_root = base / "source"
        state_root = base / "state"
        source_root.mkdir()
        source_file = source_root / "runtime.py"
        source_file.write_text("trusted-code\n", encoding="utf-8")
        old_identity = dev._portable_source_identity
        dev._portable_source_identity = _test_source_identity
        try:
            def sync(source: Path, state: Path, revision: str) -> Path:
                # This contract suite is intentionally run by the locked
                # Windows worker Python. The public WSL entry owns the real
                # fcntl lock; bypass only lock acquisition while exercising
                # every path/copy/manifest safety check below.
                return dev.sync_wsl_workspace(
                    source, state, source_revision=revision, _lock_held=True
                )

            runtime_root = sync(source_root, state_root, "one")
            destination = runtime_root / "runtime.py"
            source_stat = source_file.stat()
            source_file.write_text("changed-code\n", encoding="utf-8")
            os.utime(source_file, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
            sync(source_root, state_root, "two")
            check(destination.read_text(encoding="utf-8") == "changed-code\n", "sync detects equal-size content changes with preserved mtime")

            destination.write_text("X" * source_file.stat().st_size, encoding="utf-8")
            os.utime(destination, ns=(source_file.stat().st_atime_ns, source_file.stat().st_mtime_ns))
            sync(source_root, state_root, "three")
            check(destination.read_text(encoding="utf-8") == "changed-code\n", "sync repairs shadow tampering")

            source_file.unlink()
            source_file.mkdir()
            (source_file / "child.py").write_text("VALUE = 1\n", encoding="utf-8")
            sync(source_root, state_root, "four")
            check((runtime_root / "runtime.py" / "child.py").is_file(), "sync handles a managed file becoming a directory")

            leaf_source = base / "leaf-source"
            leaf_state = base / "leaf-state"
            leaf_source.mkdir()
            (leaf_source / "runtime.py").write_text("trusted\n", encoding="utf-8")
            leaf_runtime = sync(leaf_source, leaf_state, "one")
            outside = base / "outside.py"
            outside.write_text("safe\n", encoding="utf-8")
            leaf = leaf_runtime / "runtime.py"
            leaf.unlink()
            try:
                leaf.symlink_to(outside)
            except OSError:
                # Standard Windows accounts commonly lack symlink creation
                # privilege. Keep the security contract active by inspecting
                # the exact fail-closed implementation in that environment;
                # WSL executes the behavioral branch in normal project use.
                source = _read(ROOT / "tools" / "build" / "dev.py")
                check("destination.is_symlink()" in source, "sync identifies unsafe managed leaf links")
                check("current.is_symlink()" in source and "symbolic-link parent" in source, "sync rejects linked parents")
                check("os.replace(temporary, destination)" in source, "sync replaces managed leaves atomically")
            else:
                (leaf_source / "runtime.py").write_text("updated\n", encoding="utf-8")
                sync(leaf_source, leaf_state, "two")
                check(outside.read_text(encoding="utf-8") == "safe\n", "sync never follows a managed leaf symlink")
                check(not leaf.is_symlink(), "sync atomically replaces a managed leaf symlink")

                parent_source = base / "parent-source"
                parent_state = base / "parent-state"
                (parent_source / "package").mkdir(parents=True)
                (parent_source / "package" / "runtime.py").write_text("trusted\n", encoding="utf-8")
                parent_runtime = sync(parent_source, parent_state, "one")
                outside_dir = base / "outside-dir"
                outside_dir.mkdir()
                outside_child = outside_dir / "runtime.py"
                outside_child.write_text("safe\n", encoding="utf-8")
                shutil.rmtree(parent_runtime / "package")
                (parent_runtime / "package").symlink_to(outside_dir, target_is_directory=True)
                (parent_source / "package" / "runtime.py").write_text("updated\n", encoding="utf-8")
                try:
                    sync(parent_source, parent_state, "two")
                except dev.DevError:
                    pass
                else:
                    raise AssertionError("sync accepted a symbolic-link parent")
                check(outside_child.read_text(encoding="utf-8") == "safe\n", "parent symlink is rejected before an out-of-root write")

            (state_root / "source-manifest.json").write_text("not-json", encoding="utf-8")
            try:
                sync(source_root, state_root, "five")
            except dev.DevError:
                check(True, "sync rejects a corrupt manifest")
            else:
                raise AssertionError("sync accepted a corrupt source manifest")
        finally:
            dev._portable_source_identity = old_identity


def test_build_manifest_rejects_stale_tampered_and_escaping_artifacts() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-manifest-") as temporary:
        base = Path(temporary)
        runtime_root = base / "shadow"
        source_root = base / "source"
        runtime_root.mkdir()
        source_root.mkdir()
        portable = {"schema": "cde2.source-identity.v1", "kind": "test", "contentDigest": "a" * 64}
        runtime_identity = {"schema": "cde2.runtime-input-identity.v1", "kind": "test", "contentDigest": "b" * 64}
        inventory = {"python": {"version": "3.11", "executable": sys.executable}}
        toolchain = dev._toolchain_fingerprint(inventory)
        runtime_digest = dev._runtime_digest("b" * 64, "Release", toolchain)
        artifact_root = runtime_root / "temp" / "artifacts" / "Release" / runtime_digest[:16]
        frontend = artifact_root / "frontend"
        jolt = artifact_root / "jolt" / "JoltConsumer"
        frontend.mkdir(parents=True)
        (frontend / "index.html").write_text("frontend\n", encoding="utf-8")
        jolt.parent.mkdir(parents=True)
        jolt.write_bytes(b"jolt")
        installation = base / "installations" / runtime_digest
        installation.mkdir(parents=True)
        (installation / "runtime-manifest.json").write_text("{}\n", encoding="utf-8")
        manifest = artifact_root / "build-manifest.json"
        payload = {
            "schemaVersion": dev.BUILD_MANIFEST_SCHEMA,
            "source": {"contentDigest": {"algorithm": "sha256", "value": "a" * 64}},
            "config": "Release", "artifactVersion": runtime_digest[:16], "tools": inventory,
            "runtime": {
                "identity": runtime_identity, "inputDigest": "b" * 64,
                "digest": runtime_digest, "installation": str(installation),
            },
            "artifacts": {
                "frontend": dev._directory_artifact(frontend, runtime_root),
                "jolt": dev._artifact_file(jolt, runtime_root),
            },
        }
        manifest.write_text(json.dumps(payload), encoding="utf-8")
        old_source_identity = dev._synchronized_source_identity
        old_runtime_identity = dev._portable_runtime_identity
        old_inventory = dev._tool_inventory
        old_verify = install_payload.verify_manifest
        try:
            dev._synchronized_source_identity = lambda _source, _runtime: portable
            dev._portable_runtime_identity = lambda _root, include_files=False: runtime_identity
            dev._tool_inventory = lambda: inventory

            def fake_verify(path: Path, digest: str) -> dict[str, str]:
                if path != installation or digest != runtime_digest:
                    raise RuntimeError("wrong runtime")
                return {"runtimeDigest": digest}

            install_payload.verify_manifest = fake_verify
            check(dev.verify_build(runtime_root, source_root, "Release") == manifest, "matching content-addressed build manifest is accepted")
            jolt.write_bytes(b"tampered")
            try:
                dev.verify_build(runtime_root, source_root, "Release")
            except dev.DevError:
                check(True, "tampered native artifact is rejected")
            else:
                raise AssertionError("tampered Jolt artifact was accepted")
            jolt.write_bytes(b"jolt")
            payload["artifacts"]["jolt"]["path"] = "../../outside/JoltConsumer"
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            try:
                dev.verify_build(runtime_root, source_root, "Release")
            except dev.DevError:
                check(True, "manifest artifact path traversal is rejected")
            else:
                raise AssertionError("escaping artifact path was accepted")
        finally:
            dev._synchronized_source_identity = old_source_identity
            dev._portable_runtime_identity = old_runtime_identity
            dev._tool_inventory = old_inventory
            install_payload.verify_manifest = old_verify


def test_immutable_runtime_manifest_is_complete_and_tamper_evident() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-runtime-manifest-") as temporary:
        installation = Path(temporary) / ("c" * 64)
        payload_file = installation / "python" / "cde2" / "__init__.py"
        payload_file.parent.mkdir(parents=True)
        payload_file.write_text("VERSION = 1\n", encoding="utf-8")
        manifest = {
            "schema": install_payload.SCHEMA,
            "runtimeDigest": "c" * 64,
            "files": install_payload.payload_files(installation),
        }
        install_payload.write_json_atomic(installation / "runtime-manifest.json", manifest)
        check(install_payload.verify_manifest(installation, "c" * 64)["runtimeDigest"] == "c" * 64, "complete immutable runtime manifest verifies")
        payload_file.write_text("VERSION = 2\n", encoding="utf-8")
        try:
            install_payload.verify_manifest(installation, "c" * 64)
        except RuntimeError:
            check(True, "immutable runtime rejects modified payload files")
        else:
            raise AssertionError("runtime manifest accepted a modified payload")


def test_quick_and_full_tests_require_current_native_artifact_and_full_runs_native_gate() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-test-gates-") as temporary:
        root = Path(temporary)
        source = root / "source"
        source.mkdir()
        manifest = root / "build-manifest.json"
        manifest.write_text("{}\n", encoding="utf-8")
        consumer = root / "JoltConsumer"
        consumer.write_bytes(b"native")
        old_verify, old_select = dev.verify_build, dev._manifest_jolt_artifact
        old_check, old_frontend = dev.command_check, dev.frontend_test
        old_python, old_first_party = dev.run_python_test, dev._first_party_pytest_files
        old_run = dev.run_checked
        events: list[tuple[str, str]] = []
        try:
            dev.verify_build = lambda runtime, source_root, config: manifest
            dev._manifest_jolt_artifact = lambda runtime, path: consumer
            dev.command_check = lambda runtime, config, jolt=None: events.append(("check", str(jolt)))
            dev.frontend_test = lambda runtime: events.append(("frontend", str(runtime)))
            dev.run_python_test = lambda runtime, path, config, jolt=None: events.append(("python", path.as_posix()))
            suites = [root / "tests" / "unit" / "test_one.py", root / "tests" / "integration" / "test_two.py"]
            dev._first_party_pytest_files = lambda runtime: suites
            dev.run_checked = lambda command, *, root, label, env=None: events.append(("pytest", str(command[-1])))
            dev.command_test(root, source, "Release", full=False, quick=True)
            check(events[0] == ("check", str(consumer)), "quick tests require the manifest-selected Jolt artifact")
            check(all(name != "frontend" for name, _ in events), "quick tests omit Playwright")
            events.clear()
            dev.command_test(root, source, "Release", full=True)
            check(any(name == "frontend" for name, _ in events), "full tests execute Playwright")
            check(sum(name == "pytest" for name, _ in events) == len(suites), "full tests execute every first-party suite in isolation")
            check(any(name == "python" and value.endswith("tests/native/test_e2e_tcp.py") for name, value in events), "full tests run real Jolt TCP e2e as a no-skip process")
            dev._manifest_jolt_artifact = lambda runtime, path: (_ for _ in ()).throw(dev.DevError("missing Jolt"))
            try:
                dev.command_test(root, source, "Release", full=True)
            except dev.DevError:
                check(True, "missing native artifact fails the full gate")
            else:
                raise AssertionError("full gate skipped a missing Jolt artifact")
        finally:
            dev.verify_build, dev._manifest_jolt_artifact = old_verify, old_select
            dev.command_check, dev.frontend_test = old_check, old_frontend
            dev.run_python_test, dev._first_party_pytest_files = old_python, old_first_party
            dev.run_checked = old_run


def test_direct_script_test_environment_includes_workspace_import_roots() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-direct-test-env-") as temporary:
        root = Path(temporary)
        test_path = root / "tests" / "contract" / "test_probe.py"
        test_path.parent.mkdir(parents=True)
        test_path.write_text("from tests._support import REPO_ROOT\n", encoding="utf-8")
        captured: dict[str, object] = {}
        old_run = dev.run_checked
        try:
            def capture_run(command: object, *, root: Path, label: str, env: dict[str, str] | None = None) -> None:
                captured.update(command=command, root=root, label=label, env=env)

            dev.run_checked = capture_run
            dev.run_python_test(root, test_path, "Release")
        finally:
            dev.run_checked = old_run

        command = captured["command"]
        env = captured["env"]
        check(command == [sys.executable, str(test_path)], "quick tests retain direct-script isolation")
        check(isinstance(env, dict), "direct-script tests receive an explicit child environment")
        python_roots = env["PYTHONPATH"].split(os.pathsep)
        check(
            python_roots == [str(root / "src"), str(root)],
            "direct-script PYTHONPATH includes src and the workspace root for tests._support",
        )


def test_external_runtime_dispatcher_is_source_independent_and_path_safe() -> None:
    root_runner = _read(ROOT / "cde2.ps1")
    dispatcher = _read(ROOT / "tools" / "runtime" / "cde2-runtime.ps1")
    launcher = _read(ROOT / "tools" / "runtime" / "run.ps1")
    runtime = _read(ROOT / "tools" / "runtime" / "runtime.sh")
    check('Join-Path (Split-Path -Parent $script:Cde2Root) "cde2_runtime"' in root_runner, "default Windows runtime root is a sibling of source")
    check("current.json" in root_runner and "cde2.current-installation.v1" in root_runner, "build selects a versioned external installation")
    check('Join-Path $InstallRoot "cde2-runtime.ps1"' in root_runner, "start/stop delegate through the external stable entry")
    check('Join-Path $script:Cde2Root "launcher.py"' not in root_runner, "public start never executes mutable checkout code")
    check("installationRecord" in dispatcher and "IsPathRooted" in dispatcher and '$_ -eq ".."' in dispatcher, "dispatcher rejects absolute/traversing installation records")
    check("cde2.windows-installation.v1" in launcher and "runtimeDigest" in launcher, "installed launcher validates its runtime identity")
    check("$payloadRoot/tools/runtime.sh" in launcher, "installed launcher invokes the immutable WSL payload")
    for value in (
        "CDE2_APP_ROOT",
        "CDE2_STATIC_ROOT",
        "CDE2_EXAMPLES_ROOT",
        "CDE2_DATA_ROOT",
        "CDE2_TEMP_ROOT",
        "CDE2_EPHEMERIS_ROOT",
        "CDE2_STATE_ROOT",
        "CDE2_JOLT_EXECUTABLE",
    ):
        check(value in runtime, f"immutable runtime exports {value}")
    check("python -m cde2.operator" in runtime, "runtime starts packaged Python modules")
    check("imported outside the immutable payload" in runtime, "runtime doctor verifies Python import origins")


def test_atomic_windows_replacement_updates_existing_targets_without_null_backups() -> None:
    runner = _read(ROOT / "cde2.ps1")
    atomic_block = runner.split("function Move-Cde2FileAtomic", 1)[1].split("function Write-Cde2JsonAtomic", 1)[0]
    json_block = runner.split("function Write-Cde2JsonAtomic", 1)[1].split("function Get-Cde2StringSha256", 1)[0]
    install_block = runner.split("function Install-Cde2WindowsRuntime", 1)[1].split("function Write-OrchestratorBuildManifest", 1)[0]
    replace_calls = re.findall(r"\[IO\.File\]::Replace\(([^)]*)\)", runner, flags=re.IGNORECASE | re.DOTALL)
    check(replace_calls and all("$null" not in call for call in replace_calls), "all File.Replace calls use non-empty backup paths")
    check(".replace-backup" in atomic_block, "atomic replacement creates a unique private backup")
    check("$temporaryParent.Equals($destinationParent" in atomic_block, "atomic replacement requires a same-directory temporary file")
    check("if ($replaced" in atomic_block and "[IO.File]::Delete($backup)" in atomic_block, "atomic replacement cleans only its committed private backup")
    check("Move-Cde2FileAtomic -TemporaryPath $temporary -DestinationPath $Path" in json_block, "atomic JSON updates use the portable replacement helper")
    check("if ($sourceHash -eq $destinationHash)" in install_block, "repeat builds skip an unchanged dispatcher replacement")
    check("$dispatcherRollback" in install_block and "Move-Cde2FileAtomic -TemporaryPath $dispatcherRollback" in install_block, "dispatcher changes roll back if current.json cannot commit")
    check("Move-Cde2FileAtomic" in runner.split("function Publish-Cde2StagedRelease", 1)[1], "release rollback avoids null File.Replace backups")

    if _powershell_executable() is None:
        return
    helper_source = "function Move-Cde2FileAtomic" + runner.split("function Move-Cde2FileAtomic", 1)[1].split("function Write-Cde2JsonAtomic", 1)[0]
    json_source = "function Write-Cde2JsonAtomic" + runner.split("function Write-Cde2JsonAtomic", 1)[1].split("function Get-Cde2StringSha256", 1)[0]
    with tempfile.TemporaryDirectory(prefix="cde2-atomic-replace-") as temporary:
        root = Path(temporary)
        script = root / "atomic-replace-probe.ps1"
        script.write_text(
            "param([Parameter(Mandatory = $true)][string]$ProbeRoot)\n"
            "Set-StrictMode -Version 3.0\n"
            "$ErrorActionPreference = 'Stop'\n"
            + helper_source
            + json_source
            + r'''
$target = Join-Path $ProbeRoot "existing.txt"
$temporary = Join-Path $ProbeRoot "existing.txt.tmp"
[IO.File]::WriteAllText($target, "old", [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText($temporary, "new", [Text.UTF8Encoding]::new($false))
Move-Cde2FileAtomic -TemporaryPath $temporary -DestinationPath $target
if ([IO.File]::ReadAllText($target) -ne "new") { throw "Existing target was not updated." }
if (@(Get-ChildItem -LiteralPath $ProbeRoot -Filter "*.replace-backup" -File).Count -ne 0) {
    throw "A committed replacement left its private backup behind."
}

$jsonPath = Join-Path $ProbeRoot "current.json"
Write-Cde2JsonAtomic -Path $jsonPath -Payload ([ordered]@{ revision = 1 })
Write-Cde2JsonAtomic -Path $jsonPath -Payload ([ordered]@{ revision = 2 })
if ((Get-Content -LiteralPath $jsonPath -Raw | ConvertFrom-Json).revision -ne 2) {
    throw "Existing JSON target was not atomically updated."
}

$lockedTarget = Join-Path $ProbeRoot "locked.txt"
$lockedTemporary = Join-Path $ProbeRoot "locked.txt.tmp"
[IO.File]::WriteAllText($lockedTarget, "preserve-me", [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText($lockedTemporary, "must-not-win", [Text.UTF8Encoding]::new($false))
$lock = [IO.File]::Open($lockedTarget, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::None)
$failed = $false
try {
    Move-Cde2FileAtomic -TemporaryPath $lockedTemporary -DestinationPath $lockedTarget
}
catch {
    $failed = $true
}
finally {
    $lock.Dispose()
}
if (-not $failed) { throw "Locked replacement unexpectedly succeeded." }
if ([IO.File]::ReadAllText($lockedTarget) -ne "preserve-me") {
    throw "Failed replacement damaged the existing target."
}
Write-Output "ATOMIC_REPLACE_OK"
''',
            encoding="utf-8",
        )
        completed = _run_powershell(script, str(root))
        detail = completed.stdout + completed.stderr
        check(completed.returncode == 0, "existing-target replacement works in native PowerShell: " + detail.strip())
        check("ATOMIC_REPLACE_OK" in detail, "failed replacement preserves the previous target bytes")


def test_windows_installation_is_double_addressed_and_integrity_checked() -> None:
    root_runner = _read(ROOT / "cde2.ps1")
    dispatcher = _read(ROOT / "tools" / "runtime" / "cde2-runtime.ps1")
    launcher = _read(ROOT / "tools" / "runtime" / "run.ps1")
    check('schema = "cde2.windows-host-binding.v1"' in root_runner, "host/runtime binding has a versioned canonical schema")
    check(
        '$bindingDigest = Get-Cde2StringSha256 -Value ($binding | ConvertTo-Json -Depth 16 -Compress)' in root_runner,
        "binding digest is derived from the complete canonical host binding",
    )
    check('$runtimeRoot = Join-Path $configurationRoot $RuntimeDigest' in root_runner, "runtime content digest is the first immutable address")
    check('$destination = Join-Path $runtimeRoot $bindingDigest' in root_runner, "host binding digest is the second immutable address")
    check("bindingDigest = $bindingDigest" in root_runner and "runtimeDigest = $RuntimeDigest" in root_runner, "installation record persists both immutable identities")
    reuse_block = root_runner.split("if (Test-Path -LiteralPath $recordPath -PathType Leaf)", 1)[1].split("else {", 1)[0]
    check("$existing.runtimeDigest -ne $RuntimeDigest" in reuse_block, "installation reuse validates runtime digest")
    check("$existing.bindingDigest -ne $bindingDigest" in reuse_block, "installation reuse validates binding digest")
    check("Assert-Cde2WindowsInstallationIntegrity -InstallationRoot $destination" in reuse_block, "installation reuse verifies all checksummed bytes")

    for value in (
        "function Assert-Cde2WindowsInstallationIntegrity",
        'Join-Path $root "SHA256SUMS"',
        "checksum manifest contains an unsafe path",
        "unmanifested or missing files",
        "does not match SHA256SUMS",
    ):
        check(value in root_runner, f"source orchestrator integrity gate contains {value}")
    check("Assert-Cde2InstallationChecksums -RecordPath $InstallationRecord" in launcher, "installed launcher verifies SHA256SUMS before reading its record")
    check("dispatcherSha256" in root_runner and "dispatcherSha256" in dispatcher, "current selection authenticates the stable dispatcher")

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-installed-integrity-") as temporary:
        dispatcher_path, launcher_path, _record_path = _create_installed_runtime_fixture(Path(temporary))
        baseline = _run_powershell(dispatcher_path, "version")
        check(baseline.returncode == 0, "temporary double-addressed installation runs through dispatcher and launcher")
        check("CDE2 installed runtime" in baseline.stdout, "installed version probe reaches the authenticated launcher")

        launcher_path.write_text(_read(launcher_path) + "\n# contract tamper\n", encoding="utf-8")
        launcher_tamper = _run_powershell(dispatcher_path, "version")
        launcher_detail = launcher_tamper.stdout + launcher_tamper.stderr
        check(launcher_tamper.returncode != 0, "launcher tampering fails closed")
        check("checksum mismatch" in launcher_detail.lower(), "launcher tampering is attributed to SHA256SUMS")

        shutil.copy2(ROOT / "tools" / "runtime" / "run.ps1", launcher_path)
        dispatcher_path.write_text(_read(dispatcher_path) + "\n# contract tamper\n", encoding="utf-8")
        dispatcher_tamper = _run_powershell(dispatcher_path, "version")
        dispatcher_detail = dispatcher_tamper.stdout + dispatcher_tamper.stderr
        check(dispatcher_tamper.returncode != 0, "stable dispatcher tampering fails closed")
        check("dispatcher does not match current.json" in dispatcher_detail, "dispatcher tampering is checked against current.json")


def test_start_requires_live_wsl_build_verification() -> None:
    runner = _read(ROOT / "cde2.ps1")
    start_block = runner.split("function Invoke-Cde2Start", 1)[1].split("function Invoke-Cde2Stop", 1)[0]
    check("Assert-OrchestratorBuildCurrent | Out-Null" in start_block, "start performs the full current-build assertion")
    check("SkipWslVerification" not in start_block, "start cannot bypass live WSL manifest/artifact verification")
    assertion_block = runner.split("function Assert-OrchestratorBuildCurrent", 1)[1].split("function Invoke-Cde2Build", 1)[0]
    check(
        'Invoke-WslDev -DevArguments @("verify-build", "--config", $Config)' in assertion_block,
        "current-build assertion delegates to the WSL content/artifact verifier",
    )


def test_state_root_reaches_installed_runtime_and_rejects_mounted_windows_state() -> None:
    root_runner = _read(ROOT / "cde2.ps1")
    dispatcher = _read(ROOT / "tools" / "runtime" / "cde2-runtime.ps1")
    launcher = _read(ROOT / "tools" / "runtime" / "run.ps1")
    runtime = _read(ROOT / "tools" / "runtime" / "runtime.sh")
    check('[string]$StateRoot = ""' in root_runner, "root public entry accepts StateRoot")
    check('$StateRoot = [string]$env:CDE2_WSL_STATE_ROOT' in root_runner, "root entry honors the StateRoot environment override")
    start_block = root_runner.split("function Invoke-Cde2Start", 1)[1].split("function Invoke-Cde2Stop", 1)[0]
    stop_block = root_runner.split("function Invoke-Cde2Stop", 1)[1].split("function Assert-PackageGitState", 1)[0]
    check('$arguments += @("-StateRoot", $StateRoot)' in start_block, "start forwards StateRoot to the installed dispatcher")
    check('$arguments += @("-StateRoot", $StateRoot)' in stop_block, "stop forwards StateRoot to the installed dispatcher")
    check('[string]$StateRoot = ""' in dispatcher, "stable dispatcher accepts StateRoot")
    check('$arguments += @("-StateRoot", $StateRoot)' in dispatcher, "stable dispatcher forwards StateRoot to the versioned launcher")
    check('[string]$StateRoot = ""' in launcher, "versioned launcher accepts StateRoot")
    check('$StateRoot = [string]$record.wsl.stateRoot' in launcher, "launcher defaults StateRoot from the immutable binding record")
    check("$StateRoot.StartsWith('/mnt/', [StringComparison]::Ordinal)" in launcher, "launcher rejects state under Windows-mounted /mnt")
    check("(ConvertTo-Cde2EncodedArgument $stateRoot)" in launcher, "launcher passes the selected StateRoot to runtime.sh losslessly")
    check('$state_root == /mnt/*' in runtime, "runtime.sh independently rejects Windows-mounted state")
    check('export CDE2_STATE_ROOT="$state_root"' in runtime, "runtime exports the validated mutable StateRoot")

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-state-root-") as temporary:
        dispatcher_path, _launcher_path, _record_path = _create_installed_runtime_fixture(Path(temporary))
        rejected = _run_powershell(dispatcher_path, "version", "-StateRoot", "/mnt/cde2-state")
        detail = rejected.stdout + rejected.stderr
        check(rejected.returncode != 0, "installed dispatcher/launcher reject an explicit /mnt StateRoot")
        check("outside /mnt" in detail, "mounted-state rejection reports the native-filesystem requirement")


def test_temp_and_ephemeris_roots_reach_the_installed_runtime() -> None:
    root_runner = _read(ROOT / "cde2.ps1")
    dispatcher = _read(ROOT / "tools" / "runtime" / "cde2-runtime.ps1")
    launcher = _read(ROOT / "tools" / "runtime" / "run.ps1")
    runtime = _read(ROOT / "tools" / "runtime" / "runtime.sh")

    for parameter in ("TempRoot", "EphemerisRoot"):
        check(f'[string]${parameter} = ""' in root_runner, f"root entry accepts {parameter}")
        check(f'[string]${parameter} = ""' in dispatcher, f"stable dispatcher accepts {parameter}")
        check(f'[string]${parameter} = ""' in launcher, f"versioned launcher accepts {parameter}")
    check('$TempRoot = [string]$env:CDE2_TEMP_ROOT' in root_runner, "root entry honors CDE2_TEMP_ROOT")
    check('$EphemerisRoot = [string]$env:CDE2_EPHEMERIS_ROOT' in root_runner, "root entry honors CDE2_EPHEMERIS_ROOT")
    check('Join-Path $InstallRoot "temp"' in root_runner, "installed cache defaults below the external install root")
    check('Join-Path $script:Cde2Root "third_party\\ephemeris"' in root_runner, "raw ephemeris defaults to the checkout third-party authority")
    check('(ConvertTo-Cde2EncodedArgument $tempRootWsl)' in launcher, "launcher passes the translated temp root losslessly")
    check('(ConvertTo-Cde2EncodedArgument $ephemerisRootWsl)' in launcher, "launcher passes the translated ephemeris root losslessly")
    check('export CDE2_TEMP_ROOT="$temp_root"' in runtime, "runtime exports the disposable cache root")
    check('export CDE2_EPHEMERIS_ROOT="$ephemeris_root"' in runtime, "runtime exports the upstream ephemeris root")

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-ephemeris-roots-") as temporary:
        base = Path(temporary)
        dispatcher_path, _launcher_path, _record_path = _create_installed_runtime_fixture(base)
        temp_root = base / "cache with spaces"
        ephemeris_root = base / "source with spaces" / "third_party" / "ephemeris"
        result = _run_powershell(
            dispatcher_path,
            "version",
            "-TempRoot",
            str(temp_root),
            "-EphemerisRoot",
            str(ephemeris_root),
        )
        detail = result.stdout + result.stderr
        check(result.returncode == 0, "installed dispatcher accepts independent temp and ephemeris roots")
        check(str(temp_root) in detail, "version reports the selected temp root")
        check(str(ephemeris_root) in detail, "version reports the selected ephemeris root")


def test_jolt_build_uses_first_party_consumer_and_third_party_engine() -> None:
    driver = _read(ROOT / "tools" / "build" / "dev.py")
    expected = ROOT / "temp" / "build" / "linux" / "jolt-consumer-layout-v2" / "Release"
    check(dev.jolt_build_dir(ROOT, "Release") == expected, "Jolt build tree is isolated and generated")
    for value in (
        'root / "third_party" / "jolt" / "Build"',
        'root / "src" / "native" / "jolt_consumer"',
        'f"-DCDE2_JOLT_CONSUMER_ROOT={consumer_dir}"',
        '"-DTARGET_JOLT_CONSUMER=ON"',
        '"--target", "JoltConsumer"',
    ):
        check(value in driver, f"Jolt driver contains {value}")
    cmake = _read(ROOT / "third_party" / "jolt" / "Build" / "CMakeLists.txt")
    consumer_cmake = _read(ROOT / "src" / "native" / "jolt_consumer" / "JoltConsumer.cmake")
    check("CDE2_JOLT_CONSUMER_ROOT" in cmake, "third-party CMake discovers the separated consumer root")
    check("CMAKE_CURRENT_LIST_DIR" in consumer_cmake, "consumer CMake anchors first-party sources to itself")


def test_frontend_build_is_anchored_under_src_and_output_is_ephemeral() -> None:
    frontend = ROOT / "src" / "frontend"
    vite = _read(frontend / "vite.config.ts")
    package = json.loads(_read(frontend / "package.json"))
    playwright = _read(frontend / "playwright.config.ts")
    for value in (
        'new URL("./", import.meta.url)',
        'new URL("../../temp/build/frontend/", import.meta.url)',
        'new URL("../../temp/vite-cache/", import.meta.url)',
        "emptyOutDir: true", 'base: "/static/"', "rollupOptions",
    ):
        check(value in vite, f"Vite config contains {value}")
    check(package["scripts"]["typecheck"] == "vue-tsc --noEmit", "frontend typecheck is strict")
    check(package["scripts"]["check"] == "npm run typecheck", "frontend check performs strict analysis without a second build")
    check(package["scripts"]["test:frontend"] == "playwright test --config playwright.config.ts", "frontend test uses Playwright config")
    for value in (
        'new URL("../../tests/frontend/", import.meta.url)',
        'new URL("../../temp/test-output/playwright-report/", import.meta.url)',
        'new URL("../../temp/test-output/playwright-artifacts/", import.meta.url)',
        'const testReadyUrl = `${testBaseUrl}/static/`', "process.env.CONDA_PREFIX",
    ):
        check(value in playwright, f"Playwright config contains {value}")


def test_windows_gmat_worker_is_external_immutable_and_release_gated() -> None:
    runner = _read(ROOT / "cde2.ps1")
    environment = _read(ROOT / "config" / "environments" / "environment-gmat-worker.yml")
    for value in ("name: cde2-gmat-worker", "conda-forge", "nodefaults", "python=3.11", "aiohttp>=3.9"):
        check(value in environment, f"GMAT worker environment contains {value}")
    worker = _read(ROOT / "tools" / "gmat" / "gmat_worker.ps1")
    payload = _read(ROOT / "tools" / "gmat" / "gmat_worker.py")
    check('Join-Path $AppRoot "envs\\gmat-worker"' in worker, "GMAT environment is under user-local state")
    check('Join-Path $AppRoot "workers"' in worker, "GMAT workers are installed outside source by digest")
    check('Join-Path $WorkspaceRoot "third_party\\gmat\\R2026a.manifest.json"' in worker, "GMAT distribution is pinned by tracked manifest")
    check('$HostAddress -ne "127.0.0.1"' in worker and '$HostAddress -ne "::1"' in worker, "GMAT bridge is loopback-only")
    check("icacls.exe" in worker and '"/inheritance:r"' in worker and '"/grant:r"' in worker, "Windows token ACL is restricted")
    check("AreAccessRulesProtected" in worker and "$Rules.Count -ne 1" in worker, "worker verifies current-user-only token access")
    check('tests\\windows\\test_gmat_maneuver.py' in worker and 'tests\\windows\\test_gmat_distribution.py' in worker, "full Windows gate retains direct GMAT suites")
    check("tools\\gmat\\gmat_smoke.py" in worker, "full Windows gate retains authenticated bridge smoke")
    check("PYTHONDONTWRITEBYTECODE" in worker, "Windows GMAT gate does not write source bytecode")
    for required in (
        '"src/cde2/gmat_bridge/__main__.py"',
        '"src/cde2/runtime/source_revision.py"',
        '"config/environments/conda-lock-win-64.txt"',
        '"third_party/gmat/R2026a.manifest.json"',
    ):
        check(required in payload, f"immutable GMAT worker payload contains {required}")
    test_source = _read(ROOT / "tests" / "windows" / "test_gmat_maneuver.py")
    check("CDE2_GMAT_DIR is required" in test_source, "direct GMAT test cannot fall back to repository runtime")
    check('$script:ManagedGmatRuntime = Join-Path $script:LocalCde2Root "gmat\\R2026a"' in runner, "public runner has one managed GMAT runtime")
    check('-not $PSBoundParameters.ContainsKey("GmatSource")' in runner, "explicit GMAT source overrides the environment preference")
    check('$Action -in @("build", "package")' in runner, "GMAT source environment is bootstrap-only")
    check('-not (Test-Path -LiteralPath $script:ManagedGmatRuntime -PathType Container)' in runner, "installed managed GMAT runtime wins over a stale import preference")
    check('$GmatSource = [string]$env:CDE2_GMAT_SOURCE' in runner, "build/package honor CDE2_GMAT_SOURCE")
    check('optional GMAT import source' in runner and '-WarningOnly' in runner, "doctor reports a stale optional GMAT source without rejecting a valid managed runtime")


def test_package_contract_uses_new_source_layout_and_external_output() -> None:
    package = _read(ROOT / "tools" / "release" / "package_source.py")
    for value in (
        '"config/environments/conda-lock-linux-64.txt"', '"tools/release/env.sh"',
        '"examples/inputs/many_body_100.bin"', '"src/cde2/__init__.py"',
        '"src/frontend/package-lock.json"', '"src/native/jolt_consumer/JoltConsumer.cpp"',
        '"third_party/rebound/LICENSE"', '"third_party/reboundx/LICENSE"',
        '"third_party/jolt/LICENSE"',
    ):
        check(value in package, f"release requires new layout path {value}")
    check('root.parent / "cde2_runtime" / "packages"' in package, "source release defaults outside checkout")
    check("git archive" in package.lower() and "require_release_identity" in package, "formal package uses the exact tagged commit")
    check("static consistency" not in package.lower() and "UpdateStatic" not in package, "release has no tracked static workflow")
    check("third_party" not in package_source.ROOT_EXCLUDED_NAMES, "tracked third-party source is included")
    for name in ("data", "static", "temp", "dist", "node_modules"):
        check(name in package_source.ROOT_EXCLUDED_NAMES, f"release staging excludes {name}")


def test_root_generic_capture_preserves_exit_codes_across_powershell_hosts() -> None:
    runner = _read(ROOT / "cde2.ps1")
    native_argument_source = "function ConvertTo-Cde2ProcessArgument" + runner.split("function ConvertTo-Cde2ProcessArgument", 1)[1].split("function Read-Cde2SharedLog", 1)[0]
    child_arguments_source = "function Get-ChildPowerShellArguments" + runner.split("function Get-ChildPowerShellArguments", 1)[1].split("function Invoke-Cde2PowerShellFile", 1)[0]
    capture_source = "function Invoke-Cde2PowerShellFile" + runner.split("function Invoke-Cde2PowerShellFile", 1)[1].split("function Get-WslRunnerArguments", 1)[0]
    for value in (
        "-RedirectStandardOutput $stdoutPath", "-RedirectStandardError $stderrPath",
        "$process.Handle", "$process.WaitForExit()", "$process.HasExited",
        "$null -eq $exitCode", "[int]$exitCode", "$process.Dispose()",
    ):
        check(value in capture_source, f"generic root capture contains {value}")
    check(
        capture_source.index("$process.Handle") < capture_source.index("$process.WaitForExit()"),
        "generic root capture materializes the process handle before waiting",
    )

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-root-generic-capture-") as temporary:
        root = Path(temporary)
        child = root / "capture-child.ps1"
        child.write_text(
            "param([Parameter(Mandatory = $true)][int]$ExitCode)\n"
            "Write-Output \"GENERIC_STDOUT_$ExitCode\"\n"
            "[Console]::Error.WriteLine(\"GENERIC_STDERR_$ExitCode\")\n"
            "exit $ExitCode\n",
            encoding="utf-8",
        )
        probe = root / "generic-capture-probe.ps1"
        probe.write_text(
            "param(\n"
            "    [Parameter(Mandatory = $true)][string]$ProbeRoot,\n"
            "    [Parameter(Mandatory = $true)][string]$ChildScript\n"
            ")\n"
            "Set-StrictMode -Version 3.0\n"
            "$ErrorActionPreference = 'Stop'\n"
            "$script:PowerShellExe = (Get-Process -Id $PID -ErrorAction Stop).Path\n"
            "$script:LocalCde2Root = Join-Path $ProbeRoot 'CDE2'\n"
            + native_argument_source
            + child_arguments_source
            + capture_source
            + r'''
$success = @(Invoke-Cde2PowerShellFile -ScriptPath $ChildScript -Arguments @("0") -Capture)
foreach ($expected in @("GENERIC_STDOUT_0", "GENERIC_STDERR_0")) {
    if ($success -notcontains $expected) {
        throw "Successful capture did not return '$expected'."
    }
}
$failed = $false
try {
    Invoke-Cde2PowerShellFile -ScriptPath $ChildScript -Arguments @("7") -Capture | Out-Null
}
catch {
    $failed = $true
    if (-not $_.Exception.Message.Contains("failed with exit code 7.")) {
        throw "Non-zero capture did not preserve exit code 7: $($_.Exception.Message)"
    }
}
if (-not $failed) { throw "Non-zero capture unexpectedly succeeded." }
$captureRoot = Join-Path $script:LocalCde2Root "temp\process-capture"
if ((Test-Path -LiteralPath $captureRoot) -and @(Get-ChildItem -LiteralPath $captureRoot -File).Count -ne 0) {
    throw "Generic capture files were not cleaned precisely."
}
Write-Output "ROOT_GENERIC_CAPTURE_OK"
''',
            encoding="utf-8",
        )
        for executable in _powershell_executables():
            completed = _run_powershell(
                probe,
                str(root),
                str(child),
                executable=executable,
            )
            detail = completed.stdout + completed.stderr
            host = Path(executable).name
            check(completed.returncode == 0, f"generic root capture preserves exit codes in {host}: " + detail.strip())
            check("ROOT_GENERIC_CAPTURE_OK" in detail, f"generic root capture returns output and cleans files in {host}: " + detail.strip())


def test_root_gmat_worker_capture_waits_only_for_the_direct_child() -> None:
    runner = _read(ROOT / "cde2.ps1")
    generic_capture = runner.split("function Invoke-Cde2PowerShellFile", 1)[1].split("function Get-WslRunnerArguments", 1)[0]
    check("-RedirectStandardOutput $stdoutPath" in generic_capture and "-RedirectStandardError $stderrPath" in generic_capture, "generic WSL capture remains unchanged")
    check("return Invoke-Cde2PowerShellFile -ScriptPath $runner -Arguments $arguments -Capture:$Capture" in runner, "WSL commands retain the generic capture path")

    argument_source = "function ConvertTo-Cde2ProcessArgument" + runner.split("function ConvertTo-Cde2ProcessArgument", 1)[1].split("function Read-Cde2SharedLog", 1)[0]
    gmat_arguments_source = "function Get-GmatWorkerArguments" + runner.split("function Get-GmatWorkerArguments", 1)[1].split("function Invoke-GmatWorker", 1)[0]
    capture_source = "function Invoke-GmatWorker" + runner.split("function Invoke-GmatWorker", 1)[1].split("function ConvertFrom-Cde2LastJsonLine", 1)[0]
    capture_branch = capture_source.split("if ($Capture)", 1)[1].rsplit("\n    $arguments = Get-GmatWorkerArguments", 1)[0]
    for value in (
        'Join-Path $script:LocalCde2Root "temp\\process-capture"',
        "Start-Process", "-ResultFile $resultPath", "$process.WaitForExit()",
        "$process.HasExited", "$process.ExitCode", "$process.Dispose()",
        "Remove-Item -LiteralPath $resultPath -Force -ErrorAction Stop",
    ):
        check(value in capture_branch, f"root GMAT capture contains {value}")
    check("-RedirectStandardOutput" not in capture_branch and "-RedirectStandardError" not in capture_branch, "root GMAT capture attaches no managed redirection to the process tree")
    check("Invoke-Cde2PowerShellFile" not in capture_branch, "root GMAT capture does not use generic redirected capture")
    check("token" not in capture_branch.casefold() and "token" not in gmat_arguments_source.casefold(), "root GMAT result plumbing does not add a token to argv or output")
    check('[string]$ResultFile = ""' in gmat_arguments_source and '@("-ResultFile", $ResultFile)' in gmat_arguments_source, "root GMAT arguments expose the bounded result-file channel")
    check("return Invoke-Cde2PowerShellFile -ScriptPath $worker -Arguments $arguments" in capture_source, "non-capture root GMAT execution remains direct and unchanged")

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-root-gmat-capture-") as temporary:
        root = Path(temporary)
        fake_worker = root / "tools" / "gmat" / "gmat_worker.ps1"
        fake_worker.parent.mkdir(parents=True)
        fake_worker.write_text("# existence sentinel for the root capture probe\n", encoding="utf-8")
        grandchild = root / "fake grandchild.py"
        grandchild.write_text(
            "import time\n"
            "time.sleep(12)\n"
            "print('fake-grandchild-finished', flush=True)\n",
            encoding="utf-8",
        )
        child = root / "fake child.py"
        child.write_text(
            "import json\n"
            "import os\n"
            "import subprocess\n"
            "import sys\n"
            "with open(os.environ['CDE2_FAKE_ARGV'], 'w', encoding='utf-8', newline='\\n') as audit:\n"
            "    json.dump(sys.argv, audit)\n"
            "grandchild = subprocess.Popen(\n"
            "    [sys.executable, '-B', os.environ['CDE2_FAKE_GRANDCHILD']],\n"
            "    stdout=sys.stdout,\n"
            "    stderr=sys.stderr,\n"
            "    close_fds=False,\n"
            ")\n"
            "result_index = sys.argv.index('-ResultFile') + 1\n"
            "with open(sys.argv[result_index], 'w', encoding='utf-8', newline='\\n') as result:\n"
            "    result.write(f'GRANDCHILD_PID={grandchild.pid}\\n')\n"
            "    result.write('{\"action\":\"start\",\"ok\":true}\\n')\n"
            "os._exit(0)\n",
            encoding="utf-8",
        )
        probe = root / "root-capture-probe.ps1"
        probe.write_text(
            "param(\n"
            "    [Parameter(Mandatory = $true)][string]$ProbeRoot,\n"
            "    [Parameter(Mandatory = $true)][string]$FakeChild,\n"
            "    [Parameter(Mandatory = $true)][string]$FakeGrandchild,\n"
            "    [Parameter(Mandatory = $true)][string]$FakePython\n"
            ")\n"
            "Set-StrictMode -Version 3.0\n"
            "$ErrorActionPreference = 'Stop'\n"
            "$script:Cde2Root = $ProbeRoot\n"
            "$script:LocalCde2Root = Join-Path $ProbeRoot 'CDE2'\n"
            "$script:PowerShellExe = $FakePython\n"
            "$script:FakeChild = $FakeChild\n"
            "$GmatSource = ''\n"
            "$Distro = ''\n"
            "$WslUser = ''\n"
            "$env:CDE2_FAKE_GRANDCHILD = $FakeGrandchild\n"
            "$env:CDE2_FAKE_ARGV = Join-Path $ProbeRoot 'child-argv.json'\n"
            "$env:CDE2_GMAT_BRIDGE_TOKEN = 'CDE2_SECRET_SENTINEL'\n"
            + argument_source
            + r'''
function Get-ChildPowerShellArguments {
    param([Parameter(Mandatory = $true)][string]$ScriptPath)
    return @("-B", $script:FakeChild)
}
'''
            + gmat_arguments_source
            + capture_source
            + r'''
$watch = [Diagnostics.Stopwatch]::StartNew()
$output = @(Invoke-GmatWorker -WorkerAction "start" -SourceDigest ("a" * 64) -Capture)
$watch.Stop()
$grandchildLine = @($output | Where-Object { ([string]$_).StartsWith("GRANDCHILD_PID=") })
if ($grandchildLine.Count -ne 1) { throw "The fake child PID was not captured exactly once." }
$grandchildProcessId = [int](([string]$grandchildLine[0]).Substring("GRANDCHILD_PID=".Length))
try {
    if ($watch.Elapsed.TotalSeconds -ge 6) {
        throw "Capture waited $($watch.Elapsed.TotalSeconds) seconds for grandchild EOF."
    }
    if (-not (Get-Process -Id $grandchildProcessId -ErrorAction SilentlyContinue)) {
        throw "The grandchild was not alive when the direct child capture returned."
    }
    $captureRoot = Join-Path $script:LocalCde2Root "temp\process-capture"
    if ((Test-Path -LiteralPath $captureRoot) -and @(Get-ChildItem -LiteralPath $captureRoot -File).Count -ne 0) {
        throw "Capture files were not cleaned precisely."
    }
    $argv = Get-Content -LiteralPath $env:CDE2_FAKE_ARGV -Raw -Encoding UTF8
    if ($argv.Contains("CDE2_SECRET_SENTINEL")) { throw "The token leaked into child argv." }
    if ((@($output) -join "`n").Contains("CDE2_SECRET_SENTINEL")) { throw "The token leaked into captured output." }
    Write-Output "ROOT_DIRECT_CHILD_CAPTURE_OK elapsed=$($watch.Elapsed.TotalSeconds)"
}
finally {
    Stop-Process -Id $grandchildProcessId -Force -ErrorAction SilentlyContinue
}
''',
            encoding="utf-8",
        )
        for executable in _powershell_executables():
            completed = _run_powershell(
                probe,
                str(root),
                str(child),
                str(grandchild),
                sys.executable,
                executable=executable,
            )
            detail = completed.stdout + completed.stderr
            host = Path(executable).name
            check(completed.returncode == 0, f"root GMAT capture returns before its inherited-handle grandchild in {host}: " + detail.strip())
            check("ROOT_DIRECT_CHILD_CAPTURE_OK" in detail, f"root GMAT capture cleans its result and excludes token plumbing in {host}: " + detail.strip())


def test_installed_worker_capture_waits_only_for_the_direct_child() -> None:
    launcher = _read(ROOT / "tools" / "runtime" / "run.ps1")
    worker = _read(ROOT / "tools" / "gmat" / "gmat_worker.ps1")
    native_argument_source = "function ConvertTo-Cde2NativeArgument" + launcher.split("function ConvertTo-Cde2NativeArgument", 1)[1].split("function ConvertTo-Cde2EncodedArgument", 1)[0]
    capture_source = "function Invoke-Cde2Worker" + launcher.split("function Invoke-Cde2Worker", 1)[1].split("function Get-Cde2WorkerLease", 1)[0]
    capture_block = capture_source.split("if ($Capture)", 1)[1]
    for value in (
        'Join-Path $env:LOCALAPPDATA "CDE2\\temp\\process-capture"',
        "Start-Process", "-ResultFile $resultPath", "$process.WaitForExit()",
        "$process.HasExited", "$process.ExitCode", "$process.Dispose()",
        "Remove-Item -LiteralPath $resultPath -Force -ErrorAction SilentlyContinue",
    ):
        check(value in capture_block, f"installed worker capture contains {value}")
    check("@(& $command.Executable" not in capture_block, "installed worker capture does not wait on pipeline EOF")
    check("-RedirectStandardOutput" not in capture_block and "-RedirectStandardError" not in capture_block, "installed worker capture attaches no managed redirection to the process tree")
    check("token" not in capture_block.casefold(), "capture plumbing does not add a token to logs or argv")
    check('& $command.Executable @($command.Arguments)' in capture_block, "non-capture worker execution remains direct and unchanged")
    check('[string]$ResultFile = ""' in worker and "function Write-Cde2WorkerResult" in worker, "GMAT worker exposes a bounded result-file channel")
    check('Join-Path $AppRoot "temp\\process-capture"' in worker, "GMAT worker confines result files to user-local temporary state")

    if _powershell_executable() is None:
        return
    with tempfile.TemporaryDirectory(prefix="cde2-worker-capture-") as temporary:
        root = Path(temporary)
        grandchild = root / "fake grandchild.py"
        grandchild.write_text(
            "import time\n"
            "time.sleep(12)\n"
            "print('fake-grandchild-finished', flush=True)\n",
            encoding="utf-8",
        )
        child = root / "fake child.py"
        child.write_text(
            "import os\n"
            "import subprocess\n"
            "import sys\n"
            "grandchild = subprocess.Popen(\n"
            "    [sys.executable, '-B', os.environ['CDE2_FAKE_GRANDCHILD']],\n"
            "    stdout=sys.stdout,\n"
            "    stderr=sys.stderr,\n"
            "    close_fds=False,\n"
            ")\n"
            "result_index = sys.argv.index('-ResultFile') + 1\n"
            "with open(sys.argv[result_index], 'w', encoding='utf-8', newline='\\n') as result:\n"
            "    result.write(f'GRANDCHILD_PID={grandchild.pid}\\n')\n"
            "    result.write('{\"action\":\"start\",\"ok\":true}\\n')\n"
            "os._exit(0)\n",
            encoding="utf-8",
        )
        probe = root / "capture-probe.ps1"
        probe.write_text(
            "param(\n"
            "    [Parameter(Mandatory = $true)][string]$ProbeRoot,\n"
            "    [Parameter(Mandatory = $true)][string]$FakeChild,\n"
            "    [Parameter(Mandatory = $true)][string]$FakeGrandchild,\n"
            "    [Parameter(Mandatory = $true)][string]$FakePython\n"
            ")\n"
            "Set-StrictMode -Version 3.0\n"
            "$ErrorActionPreference = 'Stop'\n"
            "$env:LOCALAPPDATA = $ProbeRoot\n"
            "$env:CDE2_FAKE_GRANDCHILD = $FakeGrandchild\n"
            "$script:FakeChild = $FakeChild\n"
            "$script:FakePython = $FakePython\n"
            + native_argument_source
            + r'''
function Get-Cde2WorkerArguments {
    param(
        [Parameter(Mandatory = $true)][string]$WorkerAction,
        [string]$ResultFile = ""
    )
    $arguments = @("-B", $script:FakeChild)
    if (-not [string]::IsNullOrWhiteSpace($ResultFile)) {
        $arguments += @("-ResultFile", $ResultFile)
    }
    return [pscustomobject]@{
        Executable = $script:FakePython
        Arguments = $arguments
    }
}
'''
            + capture_source
            + r'''
$watch = [Diagnostics.Stopwatch]::StartNew()
$output = @(Invoke-Cde2Worker -WorkerAction "start" -Capture)
$watch.Stop()
$grandchildLine = @($output | Where-Object { ([string]$_).StartsWith("GRANDCHILD_PID=") })
if ($grandchildLine.Count -ne 1) { throw "The fake child PID was not captured exactly once." }
$grandchildProcessId = [int](([string]$grandchildLine[0]).Substring("GRANDCHILD_PID=".Length))
try {
    if ($watch.Elapsed.TotalSeconds -ge 6) {
        throw "Capture waited $($watch.Elapsed.TotalSeconds) seconds for grandchild EOF."
    }
    if (-not (Get-Process -Id $grandchildProcessId -ErrorAction SilentlyContinue)) {
        throw "The grandchild was not alive when the direct child capture returned."
    }
    $captureRoot = Join-Path $env:LOCALAPPDATA "CDE2\temp\process-capture"
    if ((Test-Path -LiteralPath $captureRoot) -and @(Get-ChildItem -LiteralPath $captureRoot -File).Count -ne 0) {
        throw "Capture files were not cleaned precisely."
    }
    Write-Output "DIRECT_CHILD_CAPTURE_OK elapsed=$($watch.Elapsed.TotalSeconds)"
}
finally {
    Stop-Process -Id $grandchildProcessId -Force -ErrorAction SilentlyContinue
}
''',
            encoding="utf-8",
        )
        for executable in _powershell_executables():
            completed = _run_powershell(
                probe,
                str(root),
                str(child),
                str(grandchild),
                sys.executable,
                executable=executable,
            )
            detail = completed.stdout + completed.stderr
            host = Path(executable).name
            check(completed.returncode == 0, f"installed capture returns before its inherited-handle grandchild in {host}: " + detail.strip())
            check("DIRECT_CHILD_CAPTURE_OK" in detail, f"installed capture cleans files and preserves returned lines in {host}: " + detail.strip())


def test_runner_propagates_native_failure() -> None:
    try:
        dev.run_checked([sys.executable, "-c", "raise SystemExit(7)"], root=ROOT, label="intentional failure")
    except subprocess.CalledProcessError as exc:
        check(exc.returncode == 7, "build driver preserves native child failure status")
    else:
        raise AssertionError("build driver accepted an intentionally failed child")


def main() -> None:
    print("=" * 72)
    print("CDE2 build/runtime configuration contracts")
    print("=" * 72)
    tests = (
        test_root_has_one_public_entry_and_no_tracked_static_output,
        test_root_runner_rejects_install_data_or_temp_roots_that_overlap_source,
        test_source_vendor_tests_and_tools_are_classified,
        test_build_entries_have_no_machine_absolute_paths,
        test_wsl_environment_is_reproducible_and_vendored_installs_are_sequential,
        test_internal_driver_exposes_only_current_low_level_commands,
        test_hybrid_workspace_policy_and_portable_wsl_runner,
        test_nested_driver_maps_shadow_back_to_windows_source,
        test_checkout_specific_state_and_external_install_roots,
        test_legacy_operator_config_is_copied_once_for_matching_source,
        test_shadow_sync_is_authoritative_and_fail_closed,
        test_build_manifest_rejects_stale_tampered_and_escaping_artifacts,
        test_immutable_runtime_manifest_is_complete_and_tamper_evident,
        test_quick_and_full_tests_require_current_native_artifact_and_full_runs_native_gate,
        test_direct_script_test_environment_includes_workspace_import_roots,
        test_external_runtime_dispatcher_is_source_independent_and_path_safe,
        test_atomic_windows_replacement_updates_existing_targets_without_null_backups,
        test_windows_installation_is_double_addressed_and_integrity_checked,
        test_start_requires_live_wsl_build_verification,
        test_state_root_reaches_installed_runtime_and_rejects_mounted_windows_state,
        test_temp_and_ephemeris_roots_reach_the_installed_runtime,
        test_jolt_build_uses_first_party_consumer_and_third_party_engine,
        test_frontend_build_is_anchored_under_src_and_output_is_ephemeral,
        test_windows_gmat_worker_is_external_immutable_and_release_gated,
        test_package_contract_uses_new_source_layout_and_external_output,
        test_root_generic_capture_preserves_exit_codes_across_powershell_hosts,
        test_root_gmat_worker_capture_waits_only_for_the_direct_child,
        test_installed_worker_capture_waits_only_for_the_direct_child,
        test_runner_propagates_native_failure,
    )
    for test in tests:
        test()
    print("\nAll build/runtime configuration contracts passed.")


if __name__ == "__main__":
    main()
