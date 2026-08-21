#!/usr/bin/env python3
"""Focused regression checks for portable first-party build configuration."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts import dev, package_source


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
    ROOT / "scripts" / "package_source.py",
    ROOT / "tools" / "wsl-run.ps1",
    ROOT / "tools" / "wsl-dev.sh",
    ROOT / "tools" / "wsl-shell.sh",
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


def test_wsl_environment_is_reproducible() -> None:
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
        (["bootstrap-frontend"], "bootstrap-frontend"),
        (["build-jolt"], "build-jolt"),
        (["check"], "check"),
        (["test"], "test"),
        (["build-frontend"], "build-frontend"),
        (["run-jolt"], "run-jolt"),
        (["exec", "--", "python", "launcher.py"], "exec"),
    ):
        parsed = parser.parse_args(arguments)
        check(parsed.command == expected, f"dev driver exposes {expected}")
    doctor = parser.parse_args(["doctor", "--profile", "wsl"])
    check(doctor.profile == "wsl", "doctor accepts the locked WSL profile")
    source = _read(ROOT / "scripts" / "dev.py")
    check('_tool("npm.cmd"' not in source, "dev driver resolves npm without a platform hard-code")
    check('"test:frontend"' in source, "dev test command includes Playwright frontend tests")
    check('"playwright", "install", "chromium"' in source, "frontend bootstrap installs Linux Chromium")


def test_hybrid_workspace_policy_is_enforced() -> None:
    driver = _read(ROOT / "scripts" / "dev.py")
    for value in (
        'WSL_STATE_ENV = "CDE2_WSL_STATE_ROOT"',
        'SOURCE_ROOT_ENV = "CDE2_SOURCE_ROOT"',
        'RUNTIME_ROOT_ENV = "CDE2_RUNTIME_ROOT"',
        'DEFAULT_WSL_STATE_ROOT = Path.home() / ".local" / "state" / "cde2_web"',
        'EXPECTED_WSL_SOURCE_ROOT = Path("/mnt/d/Code/cde2_web")',
        "sync_wsl_workspace",
        "_wsl_sync_lock",
        "prepare_wsl_workspace",
        "_require_wsl_toolchain",
        "_windows_git_probe",
    ):
        check(value in driver, f"hybrid driver contains {value}")

    check(dev._source_file_allowed(Path("frontend/src/App.vue")), "portable frontend source enters the shadow")
    check(dev._source_file_allowed(Path("temp/inputs/many_body.bin")), "tracked input fixtures enter the shadow")
    for blocked in (
        "node_modules/pkg/index.js",
        ".venv/bin/python",
        "temp/build/linux/native.o",
        "temp/test-output/result.json",
        "rebound-main/librebound.cpython-311-x86_64-linux-gnu.so",
        "native/JoltConsumer.exe",
    ):
        check(not dev._source_file_allowed(Path(blocked)), f"shadow sync rejects {blocked}")

    wrapper = _read(ROOT / "tools" / "wsl-run.ps1")
    shell = _read(ROOT / "tools" / "wsl-dev.sh")
    check("ToBase64String" in wrapper and "$EncodedArguments" in wrapper, "PowerShell preserves WSL argv with UTF-8 Base64")
    check('"-d", "Debian"' in wrapper and '"-u", "codexdev"' in wrapper, "PowerShell pins the Debian user")
    check("set -euo pipefail" in shell and "base64 --decode" in shell, "tracked LF shell validates and decodes arguments")
    check("conda activate \"$conda_env\"" in shell and "CDE2_WSL_STATE_ROOT" in shell, "shell activates only the Linux project state")
    check('$CONDA_PREFIX/bin:/usr/local/sbin' in shell, "shell removes the inherited general Windows PATH")
    check('NO_PROXY="127.0.0.1,localhost' in shell, "shell bypasses proxies for WSL loopback tests")
    check('PLAYWRIGHT_BROWSERS_PATH="$CDE2_WSL_STATE_ROOT/playwright"' in shell, "shell keeps browser binaries in Linux project state")
    check('workspace/tools/wsl-bin' in shell, "shell blocks accidental Linux Git commands")
    check((ROOT / "tools" / "wsl-bin" / "git").is_file(), "tracked WSL Git guard exists")
    check("[AllowEmptyString()]" in wrapper, "PowerShell accepts empty forwarded argv values")
    check("value_with_sentinel" in shell, "Bash preserves trailing newlines in forwarded argv values")

    vscode = json.loads(_read(ROOT / ".vscode" / "settings.json"))
    profile = vscode["terminal.integrated.profiles.windows"]["CDE2 Debian WSL"]
    check(
        profile["args"][-2:] == ["bash", "/mnt/d/Code/cde2_web/tools/wsl-shell.sh"],
        "VS Code launches the tracked WSL shell without nested quoting",
    )


def test_nested_driver_command_maps_shadow_back_to_source() -> None:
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
        dev.prepare_wsl_workspace = lambda root: captured.append(root) or runtime_root
        dev.build_jolt = lambda root, config, jobs: None
        check(
            dev.main(["--root", str(runtime_root), "build-jolt", "--config", "Release"]) == 0,
            "nested Operator driver command succeeds",
        )
        check(captured == [source_root.resolve()], "nested Operator driver maps the shadow back to Windows source")
    finally:
        dev.prepare_wsl_workspace = old_prepare
        dev.build_jolt = old_build
        for name, value in ((dev.SOURCE_ROOT_ENV, old_source), (dev.RUNTIME_ROOT_ENV, old_runtime)):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_shadow_sync_is_authoritative_and_fail_closed() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-sync-") as temporary:
        base = Path(temporary)
        source_root = base / "source"
        state_root = base / "state"
        source_root.mkdir()

        source_file = source_root / "runtime.py"
        source_file.write_text("trusted-code\n", encoding="utf-8")
        runtime_root = dev.sync_wsl_workspace(source_root, state_root, source_revision="abc-dirty")
        destination = runtime_root / "runtime.py"

        source_stat = source_file.stat()
        source_file.write_text("changed-code\n", encoding="utf-8")
        os.utime(source_file, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
        dev.sync_wsl_workspace(source_root, state_root, source_revision="def-dirty")
        check(
            destination.read_text(encoding="utf-8") == "changed-code\n",
            "sync detects an equal-size source edit with a preserved mtime",
        )

        destination.write_text("X" * source_file.stat().st_size, encoding="utf-8")
        source_stat = source_file.stat()
        os.utime(destination, ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns))
        dev.sync_wsl_workspace(source_root, state_root, source_revision="abc-dirty")
        check(destination.read_text(encoding="utf-8") == "changed-code\n", "sync repairs a modified shadow source file")

        source_file.unlink()
        source_file.mkdir()
        (source_file / "child.py").write_text("VALUE = 1\n", encoding="utf-8")
        dev.sync_wsl_workspace(source_root, state_root, source_revision="abc-dirty")
        check((runtime_root / "runtime.py" / "child.py").is_file(), "sync handles a managed file becoming a directory")

        seed = source_root / "temp" / "operator" / "config-v2.wsl.json"
        seed.parent.mkdir(parents=True)
        seed.write_text('{"seed": true}\n', encoding="utf-8")
        dev.sync_wsl_workspace(source_root, state_root, source_revision="abc-dirty")
        runtime_seed = runtime_root / seed.relative_to(source_root)
        runtime_seed.write_text('{"runtime": true}\n', encoding="utf-8")
        dev.sync_wsl_workspace(source_root, state_root, source_revision="abc-dirty")
        check('"runtime"' in runtime_seed.read_text(encoding="utf-8"), "operator config remains WSL-owned after seeding")

        link_source = base / "link-source"
        link_state = base / "link-state"
        link_source.mkdir()
        (link_source / "runtime.py").write_text("trusted-link\n", encoding="utf-8")
        link_runtime = dev.sync_wsl_workspace(link_source, link_state, source_revision="link-one")
        outside_file = base / "outside.py"
        outside_file.write_text("outside-safe\n", encoding="utf-8")
        link_destination = link_runtime / "runtime.py"
        link_destination.unlink()
        link_destination.symlink_to(outside_file)
        (link_source / "runtime.py").write_text("updated-link\n", encoding="utf-8")
        dev.sync_wsl_workspace(link_source, link_state, source_revision="link-two")
        check(outside_file.read_text(encoding="utf-8") == "outside-safe\n", "sync never follows a managed leaf symlink")
        check(not link_destination.is_symlink(), "sync atomically replaces a managed leaf symlink")

        parent_source = base / "parent-link-source"
        parent_state = base / "parent-link-state"
        (parent_source / "package").mkdir(parents=True)
        (parent_source / "package" / "runtime.py").write_text("trusted-parent\n", encoding="utf-8")
        parent_runtime = dev.sync_wsl_workspace(parent_source, parent_state, source_revision="parent-one")
        outside_dir = base / "outside-dir"
        outside_dir.mkdir()
        outside_child = outside_dir / "runtime.py"
        outside_child.write_text("outside-parent-safe\n", encoding="utf-8")
        shutil.rmtree(parent_runtime / "package")
        (parent_runtime / "package").symlink_to(outside_dir, target_is_directory=True)
        (parent_source / "package" / "runtime.py").write_text("updated-parent\n", encoding="utf-8")
        try:
            dev.sync_wsl_workspace(parent_source, parent_state, source_revision="parent-two")
        except dev.DevError:
            pass
        else:
            raise AssertionError("sync accepted a symbolic-link parent in the managed shadow")
        check(outside_child.read_text(encoding="utf-8") == "outside-parent-safe\n", "sync rejects a parent symlink before writing outside the shadow")

        (state_root / "source-manifest.json").write_text("not-json", encoding="utf-8")
        try:
            dev.sync_wsl_workspace(source_root, state_root, source_revision="abc-dirty")
        except dev.DevError:
            check(True, "sync rejects a corrupt manifest instead of executing stale files")
        else:
            raise AssertionError("sync accepted a corrupt source manifest")


def test_source_package_excludes_downloaded_ephemeris() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-package-") as temporary:
        base = Path(temporary)
        source_root = base / "source"
        ephemeris = source_root / "data" / "ephemeris"
        ephemeris.mkdir(parents=True)
        (ephemeris / "README.md").write_text("tracked guidance\n", encoding="utf-8")
        (ephemeris / "local.bsp").write_bytes(b"kernel")
        nested = ephemeris / "mission"
        nested.mkdir()
        for suffix in (".tm", ".tf", ".ti"):
            (nested / f"local{suffix}").write_bytes(b"kernel")
        for local_state in (".claude", ".worktrees", ".pytest_cache"):
            path = source_root / local_state
            path.mkdir()
            (path / "local-state.txt").write_text("ignored\n", encoding="utf-8")
        stage = base / "stage"
        package_source.stage_source(source_root, stage)
        check((stage / "data" / "ephemeris" / "README.md").is_file(), "source package keeps ephemeris guidance")
        check(not (stage / "data" / "ephemeris" / "local.bsp").exists(), "source package excludes downloaded SPICE kernels")
        check(
            not any((stage / "data" / "ephemeris" / "mission").glob("*")),
            "source package excludes nested SPICE text kernels",
        )
        check(
            all(not (stage / name).exists() for name in (".claude", ".worktrees", ".pytest_cache")),
            "source package excludes local agent, worktree, and test-cache state",
        )


def test_source_artifact_scan_allows_the_windows_gmat_worker_runtime() -> None:
    with tempfile.TemporaryDirectory(prefix="cde2-doctor-") as temporary:
        root = Path(temporary)
        gmat_runtime = root / "third_party" / "gmat" / "R2026a" / "bin"
        gmat_runtime.mkdir(parents=True)
        (gmat_runtime / "GMAT.exe").write_bytes(b"windows-worker")
        check(
            not dev._source_native_artifacts(root),
            "doctor ignores the supported Windows-only third_party GMAT runtime",
        )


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
    vscode = json.loads(_read(ROOT / ".vscode" / "settings.json"))
    check("python.defaultInterpreterPath" not in vscode, "Windows VS Code does not select a Linux interpreter as a local executable")
    check(vscode["python.terminal.activateEnvironment"] is False, "Windows VS Code does not auto-activate a native Python environment")
    check(vscode["terminal.integrated.defaultProfile.windows"] == "CDE2 Debian WSL", "VS Code defaults project terminals to Debian WSL")
    terminal = vscode["terminal.integrated.profiles.windows"]["CDE2 Debian WSL"]
    joined_arguments = " ".join(terminal["args"])
    shell = _read(ROOT / "tools" / "wsl-shell.sh")
    check(
        "wsl.exe" in terminal["path"].lower()
        and "/mnt/d/Code/cde2_web/tools/wsl-shell.sh" in joined_arguments
        and "conda_env=cde2-wsl" in shell,
        "VS Code terminal activates the Linux Conda environment through the tracked shell",
    )


def test_jolt_driver_uses_linux_shadow_artifacts_and_cmake_discovery() -> None:
    linux = dev.canonical_jolt_path(ROOT, "Release")
    check(linux == ROOT / "temp/bin/linux/Release/JoltConsumer", "Linux canonical Jolt path is stable")
    check(
        dev.jolt_build_dir(ROOT, "Release") == ROOT / "temp/build/linux/jolt-consumer/Release",
        "Linux Jolt uses an isolated single-config build tree",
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
    check("JoltConsumer.exe" not in driver and '"windows"' not in driver, "dev driver has no Windows-native Jolt path")

    wrapper = _read(ROOT / "scripts" / "build_jolt_consumer.ps1")
    check("tools\\wsl-run.ps1" in wrapper and "build-jolt" in wrapper, "PowerShell Jolt wrapper delegates to Debian WSL")
    check("Get-Command cmake" not in wrapper, "PowerShell wrapper does not duplicate CMake policy")
    check(".venv" not in wrapper, "PowerShell Jolt wrapper does not prefer a project venv")
    check("CONDA_PREFIX" not in wrapper and "python.exe" not in wrapper, "PowerShell Jolt wrapper never selects Windows build tools")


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
        'const testReadyUrl = `${testBaseUrl}/static/`',
        "url: testReadyUrl",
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
        '"test_source_revision.py"',
        '"test_time_basis.py"',
    ):
        check(value in driver, f"dev test driver contains {value}")
    check("tools\\wsl-run.ps1" in wrapper and '"test"' in wrapper, "PowerShell test wrapper delegates to Debian WSL")
    check("npm.cmd" not in wrapper, "PowerShell test wrapper has no npm.cmd dependency")
    check(".venv" not in wrapper, "PowerShell test wrapper does not prefer a project venv")
    check("CONDA_PREFIX" not in wrapper and "python.exe" not in wrapper, "PowerShell test wrapper never selects Windows test tools")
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
    check('Invoke-Step "build frontend in WSL"' in aggregate, "aggregate build includes frontend production build")
    for command in ("bootstrap-python", "bootstrap-frontend", "build-frontend", "build-jolt", '"test"'):
        check(command in aggregate, f"aggregate build delegates {command} to dev.py")
    check("npm.cmd" not in aggregate, "aggregate build has no npm.cmd dependency")
    check('Join-Path $WorkspaceRoot ".venv\\Scripts\\python.exe"' not in aggregate, "aggregate build does not select a project venv")
    check("CONDA_PREFIX" not in aggregate and "python.exe" not in aggregate, "aggregate build never selects Windows build tools")
    check("temp\\logs" not in aggregate and "Set-Content" not in aggregate, "aggregate build writes no runtime report into shared source")
    package_wrapper = _read(ROOT / "scripts" / "package_source.ps1")
    check('"exec", "--"' in package_wrapper and '"python", "scripts/package_source.py"' in package_wrapper, "source package runs through the WSL shadow")
    package = _read(ROOT / "scripts" / "package_source.py")
    for value in ("node_modules", "third_party", '"temp"', '"dist"', '"out"', '"build"', "EPHEMERIS_DOWNLOAD_SUFFIXES"):
        check(value in package, f"source package excludes {value}")
    check('runtime_root / "temp" / "package-stage"' in package, "source package stages only in Linux runtime state")
    check("tempfile.mkdtemp" in package, "concurrent source packages use independent staging directories")
    check('Path(f"{archive_base}.zip")' in package, "source package preserves dotted version names")


def test_deprecated_icx_entry_is_removed() -> None:
    check(not (ROOT / "build_with_icx.bat").exists(), "deprecated ICX entry is removed")


def main() -> None:
    print("=" * 60)
    print("Build configuration tests")
    print("=" * 60)
    test_build_entries_have_no_machine_absolute_paths()
    test_build_all_references_existing_scripts()
    test_build_all_has_no_unreal_parameters()
    test_wsl_environment_is_reproducible()
    test_dev_driver_exposes_portable_commands()
    test_hybrid_workspace_policy_is_enforced()
    test_nested_driver_command_maps_shadow_back_to_source()
    test_shadow_sync_is_authoritative_and_fail_closed()
    test_source_package_excludes_downloaded_ephemeris()
    test_source_artifact_scan_allows_the_windows_gmat_worker_runtime()
    test_windows_gmat_worker_has_an_explicit_conda_environment()
    test_windows_gmat_worker_launcher_is_loopback_and_user_scoped()
    test_jolt_driver_uses_linux_shadow_artifacts_and_cmake_discovery()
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
