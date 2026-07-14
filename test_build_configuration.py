#!/usr/bin/env python3
"""Focused regression checks for portable first-party build configuration."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WINDOWS_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
SCRIPT_REFERENCE = re.compile(r"""["'](scripts[\\/][^"']+\.ps1)["']""", re.IGNORECASE)
BUILD_ENTRY_FILES = (
    ROOT / "build_with_icx.bat",
    ROOT / "scripts" / "build_all.ps1",
    ROOT / "scripts" / "build_jolt_consumer.ps1",
    ROOT / "scripts" / "run_tests.ps1",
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


def test_jolt_wrapper_uses_cmake_discovery_and_stable_artifact() -> None:
    text = _read(ROOT / "scripts" / "build_jolt_consumer.ps1")
    for value in (
        "Visual Studio 18 2026",
        "Visual Studio 17 2022",
        "[string]$Generator",
        "-G $Generator",
        "-A x64",
    ):
        check(value not in text, f"Jolt wrapper does not hard-code {value}")
    for value in (
        "Get-Command cmake",
        '"-DCMAKE_BUILD_TYPE=$Config"',
        '"$Config\\JoltConsumer.exe"',
        'Join-Path $BuildDir "JoltConsumer.exe"',
    ):
        check(value in text, f"Jolt wrapper contains {value}")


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
    check(
        package["scripts"]["typecheck"] == "vue-tsc --noEmit",
        "npm typecheck uses vue-tsc",
    )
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
    runner = _read(ROOT / "scripts" / "run_tests.ps1")
    setup = _read(ROOT / "scripts" / "setup_python_env.ps1")
    for value in (
        'Join-Path $WorkspaceRoot "temp\\pycache"',
        'Get-ChildItem -LiteralPath $WorkspaceRoot -Filter "*.py" -File',
        'Get-ChildItem -LiteralPath (Join-Path $WorkspaceRoot "scripts") -Filter "*.py" -File',
        'Get-ChildItem -LiteralPath (Join-Path $WorkspaceRoot "cde2_operator") -Filter "*.py" -File -Recurse',
        'Get-ChildItem -LiteralPath $WorkspaceRoot -Filter "test_operator_*.py" -File',
        "npm.cmd",
        "run check",
        '"temp\\build\\jolt-consumer\\$Config\\JoltConsumer.exe"',
        "test_maneuver_protocol.py",
        "test_maneuver_runtime.py",
        "test_runtime_timing.py",
        "test_time_basis.py",
    ):
        check(value in runner, f"test runner contains {value}")
    check("out\\build" not in runner, "test runner has no legacy out/build fallback")
    check(setup.count("Invoke-Checked") >= 6, "Python setup wraps native commands")


def test_runner_propagates_native_failure() -> None:
    scratch = ROOT / "temp" / "test-output" / "build-configuration"
    scratch.mkdir(parents=True, exist_ok=True)
    fail_python = scratch / "fail-python.cmd"
    fail_python.write_text("@echo off\r\nexit /b 7\r\n", encoding="ascii")
    powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        completed = subprocess.run(
            [
                str(powershell),
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ROOT / "scripts" / "run_tests.ps1"),
                "-Python",
                str(fail_python),
                "-Config",
                "Debug",
            ],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    finally:
        fail_python.unlink(missing_ok=True)
    check(completed.returncode != 0, "run_tests exits nonzero for a failed Python command")
    check("[tests] Completed." not in completed.stdout, "run_tests does not print success after failure")


def test_aggregate_build_and_package_layout() -> None:
    aggregate = _read(ROOT / "scripts" / "build_all.ps1")
    check('Invoke-Step "build frontend"' in aggregate, "aggregate build includes frontend production build")
    check("npm.cmd" in aggregate and "run build" in aggregate, "aggregate build invokes npm build")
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
    test_jolt_wrapper_uses_cmake_discovery_and_stable_artifact()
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
