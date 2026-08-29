# Portable Build Paths Implementation Plan

> [!WARNING]
> Archived pre-cutover record. Do not execute this plan for a new task. It
> describes the former Windows full-runtime workflow, including obsolete
> repository `.conda` and `JoltConsumer.exe` paths. Current operational
> authority is `AGENTS.md`, `QUICKSTART_zh-CN.md`, `docs/build-test.md`, and
> `docs/wsl_development.md`; the primary runtime is WSL/Linux and Windows is
> GMAT-worker-only.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** Make every supported build reference portable, centralize scratch outputs under temp/, and make native build failures propagate reliably.

**Architecture:** Keep the existing PowerShell, Python, Vite, npm, and CMake entry points. Anchor paths to the owning file, use one focused standard-library regression script to guard build configuration, and normalize generated outputs without adding a new build framework.

**Tech Stack:** PowerShell 5.1+, Python 3.11 standard library, CMake 3.20+, a CMake-selected Windows generator, Node.js, npm, Vite 8, Vue 3.

## Global Constraints

- Execute in an isolated worktree created with the using-git-worktrees skill.
- Delete build_with_icx.bat; do not add an ICX replacement.
- Remove Unreal build support from cde2_web; Unreal remains in cde2_unreal.
- Add no CMake presets, CI framework, build framework, or third-party dependency.
- Build intermediates, caches, test outputs, logs, and staging files must remain under temp/.
- static/ remains the tracked deployable frontend output; dist/ remains the final package output.
- Do not relocate .conda/, .venv/, third_party/, or tracked temp/inputs/.
- Do not edit vendored REBOUND, REBOUNDx, or Jolt sources.
- Use the repository .conda interpreter by default.
- Preserve the canonical runtime path temp/build/jolt-consumer/<Config>/JoltConsumer.exe.

---

## File Map

**Create**

- test_build_configuration.py — standard-library regression checks for build references and output layout.

**Delete**

- build_with_icx.bat — deprecated, machine-bound, and unreferenced.

**Modify**

- scripts/build_all.ps1 — remove Unreal/generator probes, add frontend production build, and preserve truthful reporting.
- scripts/build_jolt_consumer.ps1 — delegate generator selection to CMake and normalize the executable path.
- scripts/run_tests.ps1 — discover Python sources, redirect bytecode, run the isolated frontend check, and propagate failures.
- scripts/setup_python_env.ps1 — propagate every Python and pip failure.
- scripts/package_source.ps1 — exclude local dependency and generated trees.
- vite.config.js and package.json — anchor Vite paths and isolate check output.
- gmat_maneuver.py and scripts/run_gmat_batch.py — centralize GMAT scratch/output paths.
- AGENTS.md, CLAUDE.md, README.md, GUIDE.md, BUILD_GUIDE.md, SOURCE_BUILD_README.md, docs/current_progress.md, and temp/README.md — synchronize commands and path policy.

**Generated**

- static/index.html and the active files under static/assets/ are refreshed only by npm run build.

---

### Task 1: Remove Invalid and Machine-Bound Build References

**Files:**

- Create: test_build_configuration.py
- Delete: build_with_icx.bat
- Modify: scripts/build_all.ps1:1-72, 110-130, 149-154

**Interfaces:**

- Consumes: repository root derived from Path(__file__).resolve().parent.
- Produces: _read(path: Path) -> str and check(condition: bool, message: str) -> None for later checks; build_all containing only cde2_web work.

- [ ] **Step 1: Write the failing regression guard**

Create test_build_configuration.py:

~~~python
#!/usr/bin/env python3
"""Focused regression checks for portable first-party build configuration."""

from __future__ import annotations

import re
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


def test_deprecated_icx_entry_is_removed() -> None:
    check(not (ROOT / "build_with_icx.bat").exists(), "deprecated ICX entry is removed")


def main() -> None:
    print("=" * 60)
    print("Build configuration tests")
    print("=" * 60)
    test_build_entries_have_no_machine_absolute_paths()
    test_build_all_references_existing_scripts()
    test_deprecated_icx_entry_is_removed()
    print("\nAll build configuration tests passed.")


if __name__ == "__main__":
    main()
~~~

- [ ] **Step 2: Run the guard and confirm RED**

Run:

~~~powershell
.\.conda\python.exe test_build_configuration.py
~~~

Expected: nonzero exit naming build_with_icx.bat or scripts/build_all.ps1 as containing a drive-letter path.

- [ ] **Step 3: Delete the deprecated ICX entry**

Run:

~~~powershell
git rm -- build_with_icx.bat
~~~

- [ ] **Step 4: Remove generator and Unreal ownership from build_all**

Replace the parameter block:

~~~powershell
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [string]$Python = "",
    [switch]$WithReboundX,
    [switch]$SkipJoltConsumer,
    [switch]$SkipTests,
    [switch]$FullTests,
    [switch]$Package
)
~~~

Delete Resolve-CMakeGenerator, Resolve-UnrealRoot, $resolvedGenerator, and the WithUE block. Replace the Jolt call with one line:

~~~powershell
& (Join-Path $WorkspaceRoot "scripts\build_jolt_consumer.ps1") -WorkspaceRoot $WorkspaceRoot -Config $Config
~~~

Replace the report object fields:

~~~powershell
$report = [pscustomobject]@{
    workspace = $WorkspaceRoot
    config = $Config
    with_reboundx = [bool]$WithReboundX
    timestamp = (Get-Date).ToString("o")
    steps = $steps
}
~~~

- [ ] **Step 5: Run the guard and parser**

Run:

~~~powershell
.\.conda\python.exe test_build_configuration.py
$tokens = $null
$errors = $null
[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path scripts\build_all.ps1), [ref]$tokens, [ref]$errors) | Out-Null
if ($errors.Count) { $errors | Format-List; exit 1 }
~~~

Expected: three PASS lines and no parser error.

- [ ] **Step 6: Commit**

~~~powershell
git add test_build_configuration.py scripts\build_all.ps1
git commit -m "chore: remove machine-bound build paths"
~~~

---

### Task 2: Make the JoltConsumer Wrapper Generator-Portable

**Files:**

- Modify: test_build_configuration.py
- Modify: scripts/build_jolt_consumer.ps1:1-44

**Interfaces:**

- Consumes: _read and check from Task 1.
- Produces: scripts/build_jolt_consumer.ps1 -Config <Debug|Release|Distribution>; canonical executable temp/build/jolt-consumer/<Config>/JoltConsumer.exe.

- [ ] **Step 1: Add the failing wrapper check**

Add:

~~~python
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
~~~

Call the new function from main().

- [ ] **Step 2: Run the guard and confirm RED**

~~~powershell
.\.conda\python.exe test_build_configuration.py
~~~

Expected: nonzero exit naming the Visual Studio default, Generator parameter, or -A x64.

- [ ] **Step 3: Replace the wrapper**

Use:

~~~powershell
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Debug"
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$SourceDir = Join-Path $WorkspaceRoot "JoltPhysics-master\Build"
$BuildDir = Join-Path $WorkspaceRoot "temp\build\jolt-consumer"
$CanonicalExe = Join-Path $BuildDir "$Config\JoltConsumer.exe"
$CMake = Get-Command cmake -ErrorAction SilentlyContinue

if (-not $CMake) { throw "cmake was not found on PATH" }
if (-not (Test-Path -LiteralPath $SourceDir)) { throw "Jolt CMake source directory not found: $SourceDir" }

New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
if (Test-Path -LiteralPath $CanonicalExe) { Remove-Item -LiteralPath $CanonicalExe -Force }

$ConfigureArgs = @(
    "-S", $SourceDir,
    "-B", $BuildDir,
    "-DCMAKE_BUILD_TYPE=$Config",
    "-DJPH_USE_DX12=OFF",
    "-DJPH_USE_VK=OFF",
    "-DJPH_USE_CPU_COMPUTE=OFF",
    "-DCPP_EXCEPTIONS_ENABLED=ON",
    "-DTARGET_UNIT_TESTS=OFF",
    "-DTARGET_HELLO_WORLD=OFF",
    "-DTARGET_PERFORMANCE_TEST=OFF",
    "-DTARGET_JOLT_CONSUMER=ON",
    "-DTARGET_SAMPLES=OFF",
    "-DTARGET_VIEWER=OFF"
)
& $CMake.Source @ConfigureArgs
if ($LASTEXITCODE -ne 0) { throw "CMake configure failed with exit code $LASTEXITCODE" }

& $CMake.Source --build $BuildDir --target JoltConsumer --config $Config --parallel
if ($LASTEXITCODE -ne 0) { throw "CMake build failed with exit code $LASTEXITCODE" }

$Candidates = @($CanonicalExe, (Join-Path $BuildDir "JoltConsumer.exe"))
$BuiltExe = $Candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $BuiltExe) { throw "JoltConsumer.exe was not produced in: $($Candidates -join ', ')" }
if ([IO.Path]::GetFullPath($BuiltExe) -ne [IO.Path]::GetFullPath($CanonicalExe)) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $CanonicalExe) | Out-Null
    Copy-Item -LiteralPath $BuiltExe -Destination $CanonicalExe -Force
}
Write-Host "Built JoltConsumer at $CanonicalExe"
~~~

- [ ] **Step 4: Run static and real build verification**

~~~powershell
.\.conda\python.exe test_build_configuration.py
.\scripts\build_jolt_consumer.ps1 -Config Debug
if (-not (Test-Path temp\build\jolt-consumer\Debug\JoltConsumer.exe)) { throw "canonical JoltConsumer missing" }
~~~

Expected: guard passes; configure/build succeeds; canonical executable exists.

- [ ] **Step 5: Commit**

~~~powershell
git add test_build_configuration.py scripts\build_jolt_consumer.ps1
git commit -m "build: make Jolt wrapper generator-portable"
~~~

---

### Task 3: Isolate Vite Cache and Check Output

**Files:**

- Modify: test_build_configuration.py
- Modify: vite.config.js:1-13
- Modify: package.json:9-13
- Regenerate: static/index.html
- Retain/regenerate: static/assets/index-BnpjHRUg.js
- Retain/regenerate: static/assets/index-CCQsWzra.css
- Retain/regenerate: static/assets/streamStore.worker-DhEBYwWE.js
- Delete: static/assets/index--Gd31krk.js
- Delete: static/assets/index-BIhughQ2.css
- Delete: static/assets/index-C16AFKHb.css
- Delete: static/assets/index-C7NzqkM-.css
- Delete: static/assets/index-CAbVVQ74.js
- Delete: static/assets/index-COXlKmDj.js
- Delete: static/assets/index-CWl2OECu.js
- Delete: static/assets/index-Cr4y-9RO.js
- Delete: static/assets/index-DOTdyIhq.js
- Delete: static/assets/index-DTHM7cum.js
- Delete: static/assets/index-DmGgpjdi.js
- Delete: static/assets/index-Dy3Q4oyX.js
- Delete: static/assets/index-QF9Na6Eu.css
- Delete: static/assets/streamStore.worker-BgGUYZEh.js
- Delete: static/assets/streamStore.worker-C_437SJa.js
- Delete: static/assets/streamStore.worker-ClKDZOoD.js
- Delete: static/assets/streamStore.worker-CuCGPznY.js
- Delete: static/assets/streamStore.worker-CuPspnz1.js
- Delete: static/assets/streamStore.worker-D7AnoXhv.js
- Delete: static/assets/streamStore.worker-ch2F19eG.js

**Interfaces:**

- Consumes: check and _read from Task 1; npm and the existing frontend source.
- Produces: npm run check -> temp/test-output/frontend-build/; npm run build -> clean static/.

- [ ] **Step 1: Add the failing Vite check**

Add import json and:

~~~python
def test_frontend_build_paths_are_anchored_and_isolated() -> None:
    vite = _read(ROOT / "vite.config.js")
    for value in (
        'from "node:url"',
        'new URL("./frontend/", import.meta.url)',
        'new URL("./static/", import.meta.url)',
        'new URL("./temp/vite-cache/", import.meta.url)',
        "cacheDir",
        "emptyOutDir: true",
    ):
        check(value in vite, f"Vite config contains {value}")

    package = json.loads(_read(ROOT / "package.json"))
    check(
        package["scripts"]["check"] == "vite build --outDir ../temp/test-output/frontend-build",
        "npm check writes to temp/test-output/frontend-build",
    )
~~~

Call the function from main().

- [ ] **Step 2: Run the guard and sentinel check to confirm RED**

~~~powershell
.\.conda\python.exe test_build_configuration.py
$sentinel = "static\assets\stale-build-sentinel.js"
Set-Content -LiteralPath $sentinel -Value "stale"
try {
    npm run build
    if (-not (Test-Path -LiteralPath $sentinel)) { throw "expected old build to leave sentinel" }
} finally {
    Remove-Item -LiteralPath $sentinel -Force -ErrorAction SilentlyContinue
}
~~~

Expected: guard fails on path anchoring or emptyOutDir; the old build leaves the sentinel.

- [ ] **Step 3: Anchor Vite paths and isolate npm check**

Replace vite.config.js:

~~~javascript
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

const frontendDir = fileURLToPath(new URL("./frontend/", import.meta.url));
const staticDir = fileURLToPath(new URL("./static/", import.meta.url));
const cacheDir = fileURLToPath(new URL("./temp/vite-cache/", import.meta.url));

export default defineConfig({
  root: frontendDir,
  cacheDir,
  plugins: [vue()],
  base: "/static/",
  build: {
    outDir: staticDir,
    emptyOutDir: true,
    assetsDir: "assets",
  },
});
~~~

Set package.json scripts:

~~~json
"scripts": {
  "dev": "vite --host 127.0.0.1",
  "build": "vite build",
  "check": "vite build --outDir ../temp/test-output/frontend-build"
}
~~~

- [ ] **Step 4: Verify syntax and caller-cwd independence**

~~~powershell
node --check vite.config.js
.\.conda\python.exe test_build_configuration.py
$repo = (Resolve-Path .).Path
Remove-Item "$repo\temp\test-output\frontend-build" -Recurse -Force -ErrorAction SilentlyContinue
Push-Location (Split-Path $repo)
try {
    npm --prefix $repo run check
    if ($LASTEXITCODE -ne 0) { throw "npm run check failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}
if (-not (Test-Path "$repo\temp\test-output\frontend-build\index.html")) { throw "isolated frontend output missing" }
git diff --exit-code -- static
~~~

Expected: check output exists under temp/ and static/ is unchanged.

- [ ] **Step 5: Verify production cleanup and refresh tracked assets**

~~~powershell
$sentinel = "static\assets\stale-build-sentinel.js"
Set-Content -LiteralPath $sentinel -Value "stale"
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "npm run build failed with exit code $LASTEXITCODE" }
    if (Test-Path -LiteralPath $sentinel) { throw "static output was not cleaned" }
} finally {
    Remove-Item -LiteralPath $sentinel -Force -ErrorAction SilentlyContinue
}
$assets = Get-ChildItem static\assets -File
if ($assets.Count -ne 3) { throw "expected 3 active assets, found $($assets.Count)" }
~~~

Expected: sentinel disappears and only current JS, CSS, and worker assets remain.

- [ ] **Step 6: Commit**

~~~powershell
git add test_build_configuration.py vite.config.js package.json static
git commit -m "build: isolate Vite build outputs"
~~~

---

### Task 4: Centralize GMAT Temporary and Batch Output Paths

**Files:**

- Modify: test_build_configuration.py
- Modify: gmat_maneuver.py:15-34, 122-165
- Modify: scripts/run_gmat_batch.py:19-21, 141-166, 206-215

**Interfaces:**

- Consumes: repository-root constants in both Python modules.
- Produces: GMAT_MANEUVER_TEMP_DIR: Path; resolve_output_dir(value: str | Path) -> Path.

- [ ] **Step 1: Add failing path checks**

Add import os and:

~~~python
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
~~~

Call both functions from main().

- [ ] **Step 2: Run the guard and confirm RED**

~~~powershell
.\.conda\python.exe test_build_configuration.py
~~~

Expected: ImportError for GMAT_MANEUVER_TEMP_DIR or resolve_output_dir.

- [ ] **Step 3: Move response files under repository temp**

Add near the gmat_maneuver.py constants:

~~~python
ROOT = Path(__file__).resolve().parent
GMAT_MANEUVER_TEMP_DIR = ROOT / "temp" / "gmat-maneuver"
~~~

Replace response-file creation:

~~~python
GMAT_MANEUVER_TEMP_DIR.mkdir(parents=True, exist_ok=True)
with tempfile.NamedTemporaryFile(
    prefix="cde2_gmat_burn_",
    suffix=".json",
    dir=GMAT_MANEUVER_TEMP_DIR,
    delete=False,
) as output:
    output_path = output.name
~~~

Keep the existing finally unlink unchanged.

- [ ] **Step 4: Resolve batch output before workers launch**

Add:

~~~python
def resolve_output_dir(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()
~~~

Change main():

~~~python
output_dir = resolve_output_dir(args.output_dir)
output_dir.mkdir(parents=True, exist_ok=True)
~~~

- [ ] **Step 5: Run focused checks**

~~~powershell
.\.conda\python.exe test_build_configuration.py
$env:PYTHONPYCACHEPREFIX = (Join-Path (Resolve-Path .).Path "temp\pycache")
.\.conda\python.exe -m py_compile gmat_maneuver.py scripts\run_gmat_batch.py
~~~

Expected: all checks pass and bytecode stays under temp/pycache.

- [ ] **Step 6: Commit**

~~~powershell
git add test_build_configuration.py gmat_maneuver.py scripts\run_gmat_batch.py
git commit -m "build: centralize GMAT scratch paths"
~~~

---

### Task 5: Make Python Setup and Test Failures Authoritative

**Files:**

- Modify: test_build_configuration.py
- Modify: scripts/setup_python_env.ps1:1-42
- Modify: scripts/run_tests.ps1:1-76

**Interfaces:**

- Consumes: canonical Jolt executable from Task 2; npm run check from Task 3; test_build_configuration.py from Task 1.
- Produces: scripts/run_tests.ps1 [-Python <command>] [-Config <name>] [-Full] with nonzero failure propagation; PYTHONPYCACHEPREFIX=temp/pycache.

- [ ] **Step 1: Add failing static and failure-injection checks**

Ensure the imports include both os and subprocess, then add:

~~~python
def test_runner_discovers_sources_and_centralizes_outputs() -> None:
    runner = _read(ROOT / "scripts" / "run_tests.ps1")
    setup = _read(ROOT / "scripts" / "setup_python_env.ps1")
    for value in (
        'Join-Path $WorkspaceRoot "temp\\pycache"',
        'Get-ChildItem -LiteralPath $WorkspaceRoot -Filter "*.py" -File',
        'Get-ChildItem -LiteralPath (Join-Path $WorkspaceRoot "scripts") -Filter "*.py" -File',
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
~~~

Call both functions from main().

- [ ] **Step 2: Run the guard and confirm RED**

~~~powershell
.\.conda\python.exe test_build_configuration.py
~~~

Expected: missing-layout assertions fail and the old runner incorrectly returns zero for fail-python.cmd.

- [ ] **Step 3: Add a checked-command helper to setup_python_env**

Add after resolving WorkspaceRoot:

~~~powershell
function Invoke-Checked {
    param(
        [string]$Name,
        [scriptblock]$Command
    )
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}
~~~

Wrap each native command:

~~~powershell
Invoke-Checked "create Python virtual environment" { & $Python -m venv $VenvDir }
Invoke-Checked "upgrade Python packaging tools" { & $VenvPython -m pip install --upgrade pip setuptools wheel }
Invoke-Checked "install Python requirements" { & $VenvPython -m pip install -r (Join-Path $WorkspaceRoot "requirements.txt") }
Invoke-Checked "install REBOUND" { & $VenvPython -m pip install -e (Join-Path $WorkspaceRoot "rebound-main") }
Invoke-Checked "install REBOUNDx" { & $VenvPython -m pip install -e (Join-Path $WorkspaceRoot "reboundx-main") }
Invoke-Checked "validate REBOUND import" { & $VenvPython -c "import rebound; print('[setup-python] REBOUND', rebound.__version__, rebound.__file__)" }
~~~

Keep REBOUNDx inside the existing WithReboundX branch.

- [ ] **Step 4: Rewrite run_tests around discovery and checked commands**

Replace scripts/run_tests.ps1 with:

~~~powershell
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [switch]$Full
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path

function Invoke-Checked {
    param(
        [string]$Name,
        [scriptblock]$Command
    )
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}

if ([string]::IsNullOrWhiteSpace($Python)) {
    $VenvPython = Join-Path $WorkspaceRoot ".venv\Scripts\python.exe"
    $CondaPython = Join-Path $WorkspaceRoot ".conda\python.exe"
    if (Test-Path -LiteralPath $VenvPython) {
        $Python = $VenvPython
    }
    elseif (Test-Path -LiteralPath $CondaPython) {
        $Python = $CondaPython
    }
    else {
        $Python = "python"
    }
}

$PycacheDir = Join-Path $WorkspaceRoot "temp\pycache"
New-Item -ItemType Directory -Force -Path $PycacheDir | Out-Null
$env:PYTHONPYCACHEPREFIX = $PycacheDir

$Consumer = Join-Path $WorkspaceRoot "temp\build\jolt-consumer\$Config\JoltConsumer.exe"
if (Test-Path -LiteralPath $Consumer) {
    $env:CDE2_JOLT_CONSUMER = $Consumer
}
else {
    Remove-Item Env:CDE2_JOLT_CONSUMER -ErrorAction SilentlyContinue
    $Consumer = $null
}

$PythonSources = @(
    Get-ChildItem -LiteralPath $WorkspaceRoot -Filter "*.py" -File
    Get-ChildItem -LiteralPath (Join-Path $WorkspaceRoot "scripts") -Filter "*.py" -File
) | Sort-Object FullName -Unique | ForEach-Object { $_.FullName }

Write-Host "[tests] Python: $Python"
if ($Consumer) { Write-Host "[tests] JoltConsumer: $Consumer" }
Invoke-Checked "compile first-party Python" { & $Python -m py_compile @PythonSources }

$Npm = (Get-Command npm.cmd -ErrorAction Stop).Source
Invoke-Checked "frontend check" { & $Npm --prefix $WorkspaceRoot run check }

$QuickTests = @(
    "test_build_configuration.py",
    "test_binary_protocol.py",
    "test_time_basis.py",
    "test_runtime_timing.py",
    "test_maneuver_protocol.py",
    "test_maneuver_runtime.py",
    "test_rebound_ephemeris.py"
)
foreach ($TestFile in $QuickTests) {
    Invoke-Checked $TestFile { & $Python (Join-Path $WorkspaceRoot $TestFile) }
}

if ($Full) {
    & $Python (Join-Path $WorkspaceRoot "scripts\download_gmat.py") --check
    if ($LASTEXITCODE -eq 0) {
        Invoke-Checked "test_gmat_maneuver.py" { & $Python (Join-Path $WorkspaceRoot "test_gmat_maneuver.py") }
    }
    else {
        Write-Warning "[tests] Skipping test_gmat_maneuver.py because the local GMAT runtime is incomplete."
    }

    if ($Consumer) {
        Invoke-Checked "test_e2e_tcp.py" { & $Python (Join-Path $WorkspaceRoot "test_e2e_tcp.py") }
    }
    else {
        Write-Warning "[tests] Skipping test_e2e_tcp.py because JoltConsumer.exe was not found for $Config."
    }
}

Write-Host "[tests] Completed."
~~~

- [ ] **Step 5: Verify failure injection, parsing, and normal checks**

~~~powershell
.\.conda\python.exe test_build_configuration.py
$files = @("scripts\setup_python_env.ps1", "scripts\run_tests.ps1")
foreach ($file in $files) {
    $tokens = $null
    $errors = $null
    [Management.Automation.Language.Parser]::ParseFile((Resolve-Path $file), [ref]$tokens, [ref]$errors) | Out-Null
    if ($errors.Count) { $errors | Format-List; exit 1 }
}
.\scripts\run_tests.ps1 -Config Debug
~~~

Expected: failure injection passes; scripts parse; frontend check and all quick tests pass; final output is [tests] Completed.

- [ ] **Step 6: Confirm bytecode stayed under temp**

~~~powershell
$tempRoot = (Resolve-Path temp).Path
$unexpected = Get-ChildItem -Path . -Recurse -Directory -Filter __pycache__ |
    Where-Object { $_.FullName -notlike "$tempRoot\*" -and $_.FullName -notmatch '\\(\.conda|\.venv|rebound-main|reboundx-main|JoltPhysics-master)\\' }
if ($unexpected) { $unexpected.FullName; throw "first-party pycache escaped temp" }
~~~

Expected: no unexpected path output.

- [ ] **Step 7: Commit**

~~~powershell
git add test_build_configuration.py scripts\setup_python_env.ps1 scripts\run_tests.ps1
git commit -m "build: propagate Python and test failures"
~~~

---

### Task 6: Add Frontend Orchestration and Safe Source Packaging

**Files:**

- Modify: test_build_configuration.py
- Modify: scripts/build_all.ps1:73-162 after Task 1
- Modify: scripts/package_source.ps1:14-49

**Interfaces:**

- Consumes: npm run build from Task 3; checked child scripts from Task 5.
- Produces: build_all report step named build frontend; source archive without local dependency or scratch trees.

- [ ] **Step 1: Add failing aggregate-build and package checks**

Add:

~~~python
def test_aggregate_build_and_package_layout() -> None:
    aggregate = _read(ROOT / "scripts" / "build_all.ps1")
    check('Invoke-Step "build frontend"' in aggregate, "aggregate build includes frontend production build")
    check("npm.cmd" in aggregate and "run build" in aggregate, "aggregate build invokes npm build")
    package = _read(ROOT / "scripts" / "package_source.ps1")
    for value in ("node_modules", "third_party", '"temp"', '"dist"', '"out"', '"build"'):
        check(value in package, f"source package excludes {value}")
~~~

Call the function from main().

- [ ] **Step 2: Run the guard and confirm RED**

~~~powershell
.\.conda\python.exe test_build_configuration.py
~~~

Expected: failure because build_all lacks the frontend step or package_source lacks local dependency exclusions.

- [ ] **Step 3: Add the frontend production step**

Immediately after setup python + REBOUND in build_all:

~~~powershell
Invoke-Step "build frontend" {
    $Npm = (Get-Command npm.cmd -ErrorAction Stop).Source
    & $Npm --prefix $WorkspaceRoot run build
    if ($LASTEXITCODE -ne 0) {
        throw "npm run build failed with exit code $LASTEXITCODE"
    }
}
~~~

- [ ] **Step 4: Build precise package exclusion arrays**

Before the package try block:

~~~powershell
$RootExcludeNames = @(
    ".git", ".conda", ".venv", ".vs", ".vscode",
    "node_modules", "third_party", "temp", "dist",
    "out", "build", "bin", "obj", "cache", "log", "logs",
    "CDE2_SourceBuild"
)
$ExcludeDirs = @($RootExcludeNames | ForEach-Object { Join-Path $WorkspaceRoot $_ })
$ExcludeDirs += @(
    "__pycache__", "*.egg-info", "Intermediate", "Binaries", "Saved",
    "DerivedDataCache", "lib-debug", "lib-development", "lib-shipping", "lib-test"
)
$ExcludeFiles = @(
    "*.pyc", "*.pyo", "*.pyd", "*.dll", "*.exe", "*.lib", "*.exp",
    "*.obj", "*.ilk", "*.pdb", "*.idb", "*.tlog", "*.lastbuildstate",
    "*.log", "*.tmp"
)
~~~

Replace robocopy:

~~~powershell
$RobocopyArgs = @($WorkspaceRoot, $StageDir, "/E", "/XD") + $ExcludeDirs + @("/XF") + $ExcludeFiles
& robocopy @RobocopyArgs | Out-Host
if ($LASTEXITCODE -gt 7) {
    throw "robocopy failed while staging source package with exit code $LASTEXITCODE"
}
~~~

- [ ] **Step 5: Verify the aggregate frontend step**

~~~powershell
.\.conda\python.exe test_build_configuration.py
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_all.ps1 -SkipJoltConsumer -SkipTests
$report = Get-Content temp\logs\source_build_report.json -Raw | ConvertFrom-Json
$frontend = $report.steps | Where-Object name -eq "build frontend"
if ($frontend.status -ne "ok") { throw "frontend step was not recorded as ok" }
~~~

Expected: build output contains “== build frontend ==” and report status is ok.

- [ ] **Step 6: Inject an npm failure into build_all**

~~~powershell
$PowerShellExe = (Get-Command powershell.exe -ErrorAction Stop).Source
$FailBin = Join-Path (Resolve-Path .).Path "temp\test-output\build-configuration\fail-bin"
New-Item -ItemType Directory -Force -Path $FailBin | Out-Null
$FailBody = "@echo off" + [Environment]::NewLine + "exit /b 9"
Set-Content -LiteralPath (Join-Path $FailBin "npm.cmd") -Encoding ASCII -Value $FailBody
$OldPath = $env:PATH
try {
    $env:PATH = "$FailBin;$OldPath"
    & $PowerShellExe -NoProfile -ExecutionPolicy Bypass -File scripts\build_all.ps1 -SkipJoltConsumer -SkipTests
    $InjectedExitCode = $LASTEXITCODE
} finally {
    $env:PATH = $OldPath
    Remove-Item -LiteralPath $FailBin -Recurse -Force -ErrorAction SilentlyContinue
}
if ($InjectedExitCode -eq 0) { throw "build_all reported success after npm exited 9" }
$FailedReport = Get-Content temp\logs\source_build_report.json -Raw | ConvertFrom-Json
$FailedFrontend = $FailedReport.steps | Where-Object name -eq "build frontend"
if ($FailedFrontend.status -ne "failed") { throw "frontend failure was not recorded" }
~~~

Expected: spawned build_all exits nonzero, does not run later steps, and records build frontend with status failed.

- [ ] **Step 7: Build and inspect a source package**

~~~powershell
$PackageRoot = Join-Path (Resolve-Path .).Path "temp\test-output\package-verification"
.\scripts\package_source.ps1 -Version verify -PackageRoot $PackageRoot
Add-Type -AssemblyName System.IO.Compression.FileSystem
$Zip = Join-Path $PackageRoot "CDE2_SourceBuild-verify.zip"
$Archive = [IO.Compression.ZipFile]::OpenRead($Zip)
try {
    $Bad = $Archive.Entries | Where-Object {
        $_.FullName -match '(^|[\\/])(node_modules|third_party|temp|dist)([\\/]|$)'
    }
    if ($Bad) { $Bad.FullName; throw "local state leaked into source archive" }
} finally {
    $Archive.Dispose()
}
if (Test-Path temp\package-stage) { throw "package stage was not cleaned" }
~~~

Expected: archive exists under temp/test-output/package-verification; no excluded entry is printed; package-stage is removed.

- [ ] **Step 8: Commit**

~~~powershell
git add test_build_configuration.py scripts\build_all.ps1 scripts\package_source.ps1
git commit -m "build: orchestrate frontend and safe packaging"
~~~

---

### Task 7: Synchronize Documentation and Run Full Verification

**Files:**

- Modify: AGENTS.md:82, 184-208, 220-228
- Modify: CLAUDE.md:71-76, 150-160, 198-204
- Modify: README.md:334-348, 512-546
- Modify: GUIDE.md:298-338
- Modify: BUILD_GUIDE.md:43-58, 116-143, 171-205
- Modify: SOURCE_BUILD_README.md:17-51
- Modify: docs/current_progress.md:1-5, 91-101
- Modify: temp/README.md:7-16, 34-40

**Interfaces:**

- Consumes: all canonical commands and paths produced by Tasks 1-6.
- Produces: one operator and agent contract for build, check, deployment, package, and temp cleanup.

- [ ] **Step 1: Replace duplicated compile lists with canonical commands**

Use this exact documentation block where development verification is described:

~~~~markdown
~~~powershell
npm run check
.\scripts\run_tests.ps1 -Config Debug
.\scripts\build_jolt_consumer.ps1 -Config Debug
npm run build
~~~

npm run check writes only to temp/test-output/frontend-build/.
npm run build refreshes the tracked deployable assets under static/.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.
~~~~

Keep scripts/download_gmat.py --check and the collision smoke test as separate optional checks where already present.

- [ ] **Step 2: Remove the machine-specific manual CMake example**

Replace BUILD_GUIDE.md:128-143:

~~~~markdown
The wrapper lets CMake select the installed generator and normalizes both
single-configuration and multi-configuration output to:

~~~text
temp\build\jolt-consumer\<Config>\JoltConsumer.exe
~~~

Do not add compiler, SDK, Visual Studio installation, or checkout-specific
absolute paths to the build scripts.
~~~~

- [ ] **Step 3: Document the full temp layout**

Update temp/README.md:

~~~text
temp/
  inputs/          tracked reusable input fixtures
  streams/         ignored JSONL/binary stream outputs
  test-output/     ignored tests and isolated frontend checks
  build/           ignored CMake/native build trees
  vite-cache/      ignored Vite dependency cache
  pycache/         ignored first-party Python bytecode
  gmat-maneuver/   ignored short-lived GMAT responses
  package-stage/   ignored source-package staging
  logs/            ignored runtime/build logs
~~~

Change its cleanup command to remove every ignored directory above while retaining temp/inputs/.

- [ ] **Step 4: Add the operator-facing distinction to GUIDE.md**

Insert this as new section 9 immediately before Troubleshooting:

~~~~markdown
## Development Build and Checks

- npm run check validates the frontend without changing static/.
- npm run build creates the deployable frontend and removes stale hashed assets.
- .\scripts\run_tests.ps1 -Config Debug compiles all first-party Python files,
  runs the isolated frontend check, and executes lightweight runtime tests.
- .\scripts\build_jolt_consumer.ps1 -Config Debug writes native products under
  temp/build/jolt-consumer/.

Use npm --prefix <repo> or the PowerShell scripts' -WorkspaceRoot parameter
from another working directory. Repository paths are anchored to the checkout.
~~~~

Rename the existing section to “## 10. Troubleshooting”.

- [ ] **Step 5: Update progress and agent handoff state**

Set docs/current_progress.md Last updated to 2026-07-10 and add a Build Hygiene section recording:

- no supported ICX or Unreal build entry remains in cde2_web;
- CMake chooses the installed generator;
- repository scratch paths follow temp/;
- run_tests.ps1 and build_all.ps1 fail nonzero on native errors.

Mirror these rules concisely in AGENTS.md and CLAUDE.md.

- [ ] **Step 6: Run the complete verification matrix**

~~~powershell
.\.conda\python.exe test_build_configuration.py

$PythonFiles = @(
    Get-ChildItem -LiteralPath . -Filter "*.py" -File
    Get-ChildItem -LiteralPath scripts -Filter "*.py" -File
) | ForEach-Object { $_.FullName }
$env:PYTHONPYCACHEPREFIX = (Join-Path (Resolve-Path .).Path "temp\pycache")
.\.conda\python.exe -m py_compile @PythonFiles

$PowerShellFiles = Get-ChildItem scripts -Filter "*.ps1" -File
foreach ($File in $PowerShellFiles) {
    $Tokens = $null
    $Errors = $null
    [Management.Automation.Language.Parser]::ParseFile($File.FullName, [ref]$Tokens, [ref]$Errors) | Out-Null
    if ($Errors.Count) { $Errors | Format-List; exit 1 }
}

node --check vite.config.js
node --check frontend\src\main.js
node --check frontend\src\workers\streamStore.worker.js
npm run check
.\scripts\run_tests.ps1 -Config Debug
npm run build
.\scripts\build_jolt_consumer.ps1 -Config Debug
~~~

Expected: every command exits 0; checks write under temp/; quick tests print PASS summaries; JoltConsumer exists at the canonical path.

- [ ] **Step 7: Verify deployed assets and path hygiene**

~~~powershell
$Html = Get-Content static\index.html -Raw
$References = [regex]::Matches($Html, '/static/assets/[^"'' ]+') | ForEach-Object { $_.Value }
foreach ($Reference in $References) {
    $Path = Join-Path (Resolve-Path .).Path ($Reference.TrimStart("/") -replace "/", "\")
    if (-not (Test-Path -LiteralPath $Path)) { throw "missing deployed asset: $Reference" }
}

git grep -n -I -E '([A-Za-z]:[/\\]|[/\\](Users|home)[/\\])' -- build_with_icx.bat scripts vite.config.js package.json gmat_maneuver.py test_build_configuration.py ':(exclude)docs/**'
if ($LASTEXITCODE -eq 0) { throw "machine-bound path remains" }
if ($LASTEXITCODE -ne 1) { throw "path scan failed with exit code $LASTEXITCODE" }

git diff --check
git status --short
~~~

Expected: referenced assets exist; path scan returns Git no-match code 1; diff check is clean; status contains only intended documentation changes.

- [ ] **Step 8: Commit documentation**

~~~powershell
git add AGENTS.md CLAUDE.md README.md GUIDE.md BUILD_GUIDE.md SOURCE_BUILD_README.md docs\current_progress.md temp\README.md
git commit -m "docs: document portable build layout"
~~~

- [ ] **Step 9: Final clean-state evidence**

~~~powershell
git status --short
git log -7 --oneline
~~~

Expected: clean worktree and seven focused implementation commits after the plan/spec commits.
