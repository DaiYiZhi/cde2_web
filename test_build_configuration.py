#!/usr/bin/env python3
"""Focused regression checks for portable first-party build configuration."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts import dev


ROOT = Path(__file__).resolve().parent
WINDOWS_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
SCRIPT_REFERENCE = re.compile(r"""["'](scripts[\\/][^"']+\.ps1)["']""", re.IGNORECASE)
BUILD_ENTRY_FILES = (
    ROOT / "environment-wsl.yml",
    ROOT / "scripts" / "dev.py",
    ROOT / "scripts" / "build_all.ps1",
    ROOT / "scripts" / "build_jolt_consumer.ps1",
    ROOT / "scripts" / "run_tests.ps1",
    ROOT / "scripts" / "run_gmat_bridge.py",
    ROOT / "scripts" / "start_gmat_bridge.ps1",
    ROOT / "scripts" / "setup_gmat_worker.ps1",
    ROOT / "scripts" / "setup_python_env.ps1",
    ROOT / "scripts" / "package_source.ps1",
)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def test_build_entries_have_no_machine_absolute_paths() -> None:
    violations = []
    for path in BUILD_ENTRY_FILES:
        if not path.exists():
            continue
        for line_number, line in enumerate(_read(path).splitlines(), start=1):
            if WINDOWS_ABSOLUTE_PATH.search(line):
                violations.append(f"{path.relative_to(ROOT)}:{line_number}: {line.strip()}")
    check(not violations, "no drive-letter build paths: " + "; ".join(violations))


def test_build_all_references_existing_scripts() -> None:
    text = _read(ROOT / "scripts" / "build_all.ps1")
    references = sorted(set(SCRIPT_REFERENCE.findall(text)))
    missing = [value for value in references if not (ROOT / value.replace("\\", "/")).is_file()]
    check(not missing, "build_all references only existing scripts: " + ", ".join(missing))


def test_build_all_has_no_unreal_parameters() -> None:
    text = _read(ROOT / "scripts" / "build_all.ps1")
    for value in ("WithUE", "UnrealRoot", "Build-JoltForUnreal"):
        check(value not in text, f"build_all does not contain Unreal parameter {value}")


def test_wsl_environment_is_reproducible_and_miniconda_compatible() -> None:
    text = _read(ROOT / "environment-wsl.yml")
    for value in (
        "name: cde2-wsl",
        "conda-forge",
        "nodefaults",
        "python=3.11",
        "nodejs=24",
        "cmake>=",
        "ninja>=",
        "cxx-compiler",
        "numpy>=",
        "pip>=",
        "glib",
        "nss",
        "libxkbcommon",
        "mesalib",
        "fontconfig",
        "fonts-conda-ecosystem",
        "TMPDIR: /tmp",
        "TEMP: /tmp",
        "TMP: /tmp",
    ):
        check(value in text, f"WSL environment contains {value}")
    check("-r requirements.txt" not in text, "WSL environment does not install duplicate PyPI REBOUND requirements")
    check("-e ./rebound-main" not in text and "-e ./reboundx-main" not in text, "WSL YAML avoids the non-sequential editable build trap")
    check("Miniforge" not in text, "WSL environment does not require Miniforge")
    check("docker" not in text.lower(), "WSL environment does not make Docker a runtime dependency")


def test_dev_driver_exposes_portable_commands() -> None:
    parser = dev._parser()
    for arguments, expected in (
        (["doctor"], "doctor"),
        (["bootstrap-python"], "bootstrap-python"),
        (["build-jolt"], "build-jolt"),
        (["check"], "check"),
        (["test"], "test"),
        (["build-frontend"], "build-frontend"),
        (["run-jolt"], "run-jolt"),
    ):
        parsed = parser.parse_args(arguments)
        check(parsed.command == expected, f"dev driver exposes {expected}")
    doctor = parser.parse_args(["doctor", "--profile", "wsl"])
    check(doctor.profile == "wsl", "doctor accepts the locked WSL profile")
    source = _read(ROOT / "scripts" / "dev.py")
    check('_tool("npm.cmd"' not in source, "dev driver resolves npm without a platform hard-code")
    check('"test:frontend"' in source, "dev test command includes Playwright frontend tests")


def test_windows_gmat_worker_has_an_explicit_conda_environment() -> None:
    environment = _read(ROOT / "environment-gmat-worker.yml")
    for value in ("name: cde2-gmat-worker", "conda-forge", "nodefaults", "python=3.11", "aiohttp>=3.9"):
        check(value in environment, f"GMAT worker environment contains {value}")
    setup = _read(ROOT / "scripts" / "setup_gmat_worker.ps1")
    check("environment-gmat-worker.yml" in setup and "env update" in setup and "--prune" in setup, "worker setup converges from the declarative Conda specification")
    check(".conda" not in setup and ".venv" not in setup, "worker setup never reuses repository environments")
    check('"--prefix", $EnvironmentPrefix' in setup, "worker setup bypasses global Conda env directories")
    check("runtime-config\\conda-envs" in setup and "OneDrive" in setup, "worker setup pins a non-OneDrive runtime-config prefix")
    check("Start-Process" in setup and "CondaProcess.ExitCode" in setup and "WorkerPython" in setup, "worker setup waits for native Windows processes and checks their exit codes")
    probe_match = re.search(r'^\$PythonProbe = "([^"]+)"$', setup, flags=re.MULTILINE)
    check(probe_match is not None and not re.search(r"\s", probe_match.group(1)), "worker setup Python -c probe survives PowerShell 5.1 argument joining")
    probe = probe_match.group(1)
    check("sys.version_info[:2]!=(3,11)" in probe and "__import__('aiohttp')" in probe and "__import__('numpy')" in probe, "worker setup verifies Python 3.11 with aiohttp and numpy")


def test_windows_gmat_worker_launcher_is_loopback_and_user_scoped() -> None:
    runner = _read(ROOT / "scripts" / "run_gmat_bridge.py")
    wrapper = _read(ROOT / "scripts" / "start_gmat_bridge.ps1")
    check('"127.0.0.1"' in runner and '"0.0.0.0"' not in runner, "bridge runner defaults to loopback")
    check("_require_loopback(args.host)" in runner, "bridge runner rejects a non-loopback override")
    check('ROOT.parent / "runtime-config" / "gmat-bridge.token"' in runner, "bridge token defaults outside the checkout")
    check("RotatingFileHandler" in runner and '"LOCALAPPDATA"' in runner, "bridge logs rotate under local app data")
    check('len(token.encode("utf-8")) < 32' in runner, "bridge runner enforces a 32-byte token floor")
    check('"--create-token"' in runner and "--create-token is disabled" in runner and "start_gmat_bridge.ps1" in runner, "bridge runner rejects insecure token creation and points to the Windows ACL wrapper")
    check('raise SystemExit("could not determine the GMAT worker source commit")' in runner and 'return ""' not in runner, "bridge source probe requires a traceable Git commit")
    check("dirty = status.stdout.splitlines()" in runner and 'line[3:] != ".codex/config.toml"' not in runner, "bridge source probe rejects every dirty checkout entry")
    check("shutdown_timeout=HTTP_SHUTDOWN_TIMEOUT_S" in runner and "handler_cancellation=True" in runner, "bridge bounds HTTP shutdown and cancels disconnected handlers")
    check('$HostAddress = "127.0.0.1"' in wrapper and '"0.0.0.0"' not in wrapper, "PowerShell bridge wrapper is loopback-only")
    check("runtime-config\\gmat-bridge.token" in wrapper, "PowerShell bridge wrapper uses the sibling runtime-config directory")
    check("cde2-gmat-worker" in wrapper and "conda.exe" in wrapper and "EnvironmentPrefix" in wrapper, "PowerShell bridge wrapper uses the dedicated Conda worker environment")
    check('Join-Path $EnvironmentPrefix "python.exe"' in wrapper and "runtime-config\\conda-envs" in wrapper, "PowerShell bridge wrapper bypasses global Conda env directories")
    check("Start-Process" in wrapper and "BridgeProcess.ExitCode" in wrapper and "WorkerPython" in wrapper, "PowerShell bridge wrapper waits for the worker and propagates its exit code")
    check(".conda" not in wrapper and ".venv" not in wrapper, "PowerShell bridge wrapper never reuses repository environments")
    check("icacls.exe" in wrapper and '"/inheritance:r"' in wrapper and '"/grant:r"' in wrapper and "$AclProcess.ExitCode" in wrapper and "Set-Acl" not in wrapper, "PowerShell bridge wrapper idempotently restricts the token ACL without owner privileges")
    check("AreAccessRulesProtected" in wrapper and "$TokenRules.Count -ne 1" in wrapper and "FileSystemRights -band $ExpectedRights" in wrapper, "PowerShell bridge wrapper verifies the current-user-only token ACL")
    check('"status"' in wrapper and '"--porcelain=v1"' in wrapper and '"--untracked-files=normal"' in wrapper and "$GitStatus.Count -ne 0" in wrapper, "PowerShell bridge wrapper refuses a dirty Windows worker checkout")
    check("$GitProcess.ExitCode" in wrapper and "$LASTEXITCODE" not in wrapper, "PowerShell bridge Git probes use the native process exit code")
    probe_match = re.search(r'^\$PythonProbe = "([^"]+)"$', wrapper, flags=re.MULTILINE)
    check(probe_match is not None and not re.search(r"\s", probe_match.group(1)), "PowerShell bridge Python -c probe survives PowerShell 5.1 argument joining")
    probe = probe_match.group(1)
    check("sys.version_info[:2]!=(3,11)" in probe and "__import__('aiohttp')" in probe and "__import__('numpy')" in probe, "PowerShell bridge wrapper verifies Python 3.11 with aiohttp and numpy")
    vscode = _read(ROOT / ".vscode" / "settings.json")
    check(".local/share/anaconda3/envs/cde2-wsl/bin/python" in vscode, "VS Code uses the official Anaconda project environment")


def test_jolt_driver_uses_platform_artifacts_and_cmake_discovery() -> None:
    check(dev.jolt_executable_name("Windows") == "JoltConsumer.exe", "Windows Jolt artifact has .exe suffix")
    check(dev.jolt_executable_name("Linux") == "JoltConsumer", "Linux Jolt artifact has no suffix")
    windows = dev.canonical_jolt_path(ROOT, "Release", "Windows")
    linux = dev.canonical_jolt_path(ROOT, "Release", "Linux")
    check(windows == ROOT / "temp/bin/windows/Release/JoltConsumer.exe", "Windows canonical Jolt path is stable")
    check(linux == ROOT / "temp/bin/linux/Release/JoltConsumer", "Linux canonical Jolt path is stable")
    check(
        dev.jolt_build_dir(ROOT, "Release", "Linux") == ROOT / "temp/build/linux/jolt-consumer/Release",
        "Linux Jolt uses an isolated single-config build tree",
    )
    check(
        dev.jolt_build_dir(ROOT, "Release", "Windows") == ROOT / "temp/build/windows/jolt-consumer",
        "Windows Jolt uses a platform-specific multi-config build tree",
    )

    driver = _read(ROOT / "scripts" / "dev.py")
    for value in (
        'cmake = _tool("cmake")',
        '"-DCMAKE_BUILD_TYPE={config}"',
        '"-DTARGET_JOLT_CONSUMER=ON"',
        'configure.extend(("-G", "Ninja"))',
        '"--target", "JoltConsumer"',
    ):
        check(value in driver, f"Jolt driver contains {value}")

    wrapper = _read(ROOT / "scripts" / "build_jolt_consumer.ps1")
    check("scripts\\dev.py" in wrapper and "build-jolt" in wrapper, "PowerShell Jolt wrapper delegates to dev.py")
    check("Get-Command cmake" not in wrapper, "PowerShell wrapper does not duplicate CMake policy")
    check(".venv" not in wrapper, "PowerShell Jolt wrapper does not prefer a project venv")
    check("CONDA_PREFIX" in wrapper, "PowerShell Jolt wrapper prefers the active Conda environment")


def test_frontend_build_paths_are_anchored_and_isolated() -> None:
    vite = _read(ROOT / "vite.config.ts")
    for value in (
        'from "node:url"',
        'new URL("./frontend/", import.meta.url)',
        'new URL("./static/", import.meta.url)',
        'new URL("./temp/vite-cache/", import.meta.url)',
        "cacheDir",
        "emptyOutDir: true",
        'order: "pre"',
        "rollupOptions",
        'new URL("./frontend/index.html", import.meta.url)',
        'new URL("./frontend/operator.html", import.meta.url)',
    ):
        check(value in vite, f"Vite config contains {value}")

    check((ROOT / "frontend" / "operator.html").is_file(), "Operator frontend entry exists")

    package = json.loads(_read(ROOT / "package.json"))
    check(package["scripts"]["typecheck"] == "vue-tsc --noEmit", "npm typecheck uses vue-tsc")
    check(
        package["scripts"]["check"] == "npm run typecheck && vite build --outDir ../temp/test-output/frontend-build",
        "npm check typechecks and writes to temp/test-output/frontend-build",
    )
    check(
        package["scripts"]["test:frontend"] == "playwright test --config playwright.config.ts",
        "npm frontend test uses the repository Playwright config",
    )

    playwright = _read(ROOT / "playwright.config.ts")
    for value in (
        'testDir: "./frontend/tests"',
        'outputFolder: "temp/test-output/playwright-report"',
        'outputDir: "temp/test-output/playwright-artifacts"',
        'process.env.CONDA_PREFIX',
        'process.env.LD_LIBRARY_PATH',
        'process.env.FONTCONFIG_PATH',
    ):
        check(value in playwright, f"Playwright config contains {value}")


def test_gmat_maneuver_temp_is_repo_local() -> None:
    from gmat_maneuver import GMAT_MANEUVER_TEMP_DIR

    check(
        GMAT_MANEUVER_TEMP_DIR.resolve() == (ROOT / "temp" / "gmat-maneuver").resolve(),
        "GMAT maneuver responses use temp/gmat-maneuver",
    )
    check(
        "dir=GMAT_MANEUVER_TEMP_DIR" in _read(ROOT / "gmat_maneuver.py"),
        "NamedTemporaryFile receives the repository temp directory",
    )


def test_gmat_batch_output_is_resolved_before_child_cwd() -> None:
    from scripts.run_gmat_batch import resolve_output_dir

    original = Path.cwd()
    try:
        os.chdir(ROOT / "temp")
        expected = (ROOT / "temp" / "relative-gmat-output").resolve()
        check(resolve_output_dir("relative-gmat-output") == expected, "relative GMAT output resolves once")
    finally:
        os.chdir(original)


def test_runner_discovers_sources_and_centralizes_outputs() -> None:
    driver = _read(ROOT / "scripts" / "dev.py")
    wrapper = _read(ROOT / "scripts" / "run_tests.ps1")
    for value in (
        'root / "temp" / "pycache"',
        'root.glob("*.py")',
        '(root / "scripts").glob("*.py")',
        '"test_operator_*.py"',
        '"test_gmat_bridge_*.py"',
        '"test_maneuver_protocol.py"',
        '"test_maneuver_runtime.py"',
        '"test_runtime_timing.py"',
        '"test_time_basis.py"',
    ):
        check(value in driver, f"dev test driver contains {value}")
    check("scripts\\dev.py" in wrapper and '"test"' in wrapper, "PowerShell test wrapper delegates to dev.py")
    check("npm.cmd" not in wrapper, "PowerShell test wrapper has no npm.cmd dependency")
    check(".venv" not in wrapper, "PowerShell test wrapper does not prefer a project venv")
    check("CONDA_PREFIX" in wrapper, "PowerShell test wrapper prefers the active Conda environment")
    forbidden_environment_name = "System" + "Root"
    check(
        forbidden_environment_name not in _read(Path(__file__)),
        "build configuration test has no Windows environment-root dependency",
    )


def test_runner_propagates_native_failure() -> None:
    try:
        dev.run_checked(
            [sys.executable, "-c", "raise SystemExit(7)"],
            root=ROOT,
            label="intentional failure",
        )
    except subprocess.CalledProcessError as exc:
        check(exc.returncode == 7, "dev runner preserves a failed command's exit code")
    else:
        raise AssertionError("dev runner accepted an intentionally failed command")


def test_aggregate_build_and_package_layout() -> None:
    aggregate = _read(ROOT / "scripts" / "build_all.ps1")
    check('Invoke-Step "build frontend"' in aggregate, "aggregate build includes frontend production build")
    for command in ("build-frontend", "build-jolt", '"test"'):
        check(command in aggregate, f"aggregate build delegates {command} to dev.py")
    check("npm.cmd" not in aggregate, "aggregate build has no npm.cmd dependency")
    check('Join-Path $WorkspaceRoot ".venv\\Scripts\\python.exe"' not in aggregate, "aggregate build does not select a project venv")
    check("CONDA_PREFIX" in aggregate, "aggregate build prefers the active Conda environment")
    package = _read(ROOT / "scripts" / "package_source.ps1")
    for value in ("node_modules", "third_party", '"temp"', '"dist"', '"out"', '"build"'):
        check(value in package, f"source package excludes {value}")


def test_deprecated_icx_entry_is_removed() -> None:
    check(not (ROOT / "build_with_icx.bat").exists(), "deprecated ICX entry is removed")


def main() -> None:
    print("=" * 60)
    print("Build configuration tests")
    print("=" * 60)
    test_build_entries_have_no_machine_absolute_paths()
    test_build_all_references_existing_scripts()
    test_build_all_has_no_unreal_parameters()
    test_wsl_environment_is_reproducible_and_miniconda_compatible()
    test_dev_driver_exposes_portable_commands()
    test_windows_gmat_worker_has_an_explicit_conda_environment()
    test_windows_gmat_worker_launcher_is_loopback_and_user_scoped()
    test_jolt_driver_uses_platform_artifacts_and_cmake_discovery()
    test_frontend_build_paths_are_anchored_and_isolated()
    test_gmat_maneuver_temp_is_repo_local()
    test_gmat_batch_output_is_resolved_before_child_cwd()
    test_runner_discovers_sources_and_centralizes_outputs()
    test_runner_propagates_native_failure()
    test_aggregate_build_and_package_layout()
    test_deprecated_icx_entry_is_removed()
    print("\nAll build configuration tests passed.")


if __name__ == "__main__":
    main()
