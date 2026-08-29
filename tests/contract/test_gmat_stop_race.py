"""Regression contracts for ownership-safe, idempotent GMAT shutdown."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "tools" / "gmat" / "gmat_worker.ps1"


def _function_source(source: str, name: str) -> str:
    marker = f"function {name}"
    start = source.index(marker)
    brace = source.index("{", start)
    depth = 0
    for index in range(brace, len(source)):
        character = source[index]
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1] + "\n"
    raise AssertionError(f"PowerShell function is not balanced: {name}")


def _powershell_hosts() -> list[str]:
    if os.name != "nt":
        return []
    hosts: list[str] = []
    seen: set[str] = set()
    for name in ("powershell.exe", "pwsh.exe", "pwsh"):
        executable = shutil.which(name)
        if executable is None:
            continue
        key = str(Path(executable).resolve()).casefold()
        if key not in seen:
            seen.add(key)
            hosts.append(executable)
    return hosts


def _run_powershell(host: str, script: Path) -> subprocess.CompletedProcess[str]:
    command = [host, "-NoLogo", "-NoProfile"]
    if Path(host).name.casefold() == "powershell.exe":
        command.extend(("-ExecutionPolicy", "Bypass"))
    command.extend(("-File", str(script)))
    environment = os.environ.copy()
    if Path(host).name.casefold() == "powershell.exe":
        system_root = environment.get("SystemRoot", r"C:\Windows")
        environment["PSModulePath"] = str(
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
        env=environment,
    )


def test_stop_contract_revalidates_both_signals_and_removes_only_matching_state() -> None:
    source = WORKER.read_text(encoding="utf-8-sig")
    stop = _function_source(source, "Invoke-Stop")
    signal = _function_source(source, "Send-OwnedProcessStop")
    remove = _function_source(source, "Remove-OwnershipStateIfMatch")
    mutation_lock = _function_source(source, "Invoke-WithStateMutationLock")

    assert "$GracefulSignalSent = Send-OwnedProcessStop -State $State" in stop
    assert "$ForceSignalSent = Send-OwnedProcessStop -State $State -Force" in stop
    assert "Get-OwnedProcess -State $State -RequireCommandLine" in signal
    assert "Stop-Process -Id $OwnedProcess.Id -Force:$Force -ErrorAction Stop" in signal
    assert "Test-StopProcessNotFoundError" in signal
    assert "ownership evidence changed before the stop signal" in signal
    assert "PID was reused after ownership validation" in signal
    assert "Remove-OwnershipStateIfMatch -ExpectedState $State" in stop
    assert "Test-OwnershipStateMatch -Expected $ExpectedState -Actual $CurrentState" in remove
    assert "[System.IO.FileShare]::None" in mutation_lock
    assert "Stop-Process -Id $Process.Id" not in stop
    assert "Wait-Process" not in stop


def test_stop_signal_races_are_idempotent_but_security_failures_remain_fatal() -> None:
    hosts = _powershell_hosts()
    if not hosts:
        return

    source = WORKER.read_text(encoding="utf-8-sig")
    tested_source = "".join(
        _function_source(source, name)
        for name in ("Test-StopProcessNotFoundError", "Send-OwnedProcessStop")
    )
    probe_source = r'''
$ErrorActionPreference = "Stop"
$script:Live = $true
$script:OwnershipMatches = $true
$script:Mode = ""
$script:ForceObserved = $false
$script:Process = [pscustomobject]@{ Id = 42384 }
$script:State = [pscustomobject]@{ pid = 42384 }

function New-ProbeError {
    param(
        [Parameter(Mandatory = $true)][string]$Id,
        [Parameter(Mandatory = $true)][System.Management.Automation.ErrorCategory]$Category
    )
    $Exception = [System.InvalidOperationException]::new($Id)
    return [System.Management.Automation.ErrorRecord]::new($Exception, $Id, $Category, 42384)
}

function Get-OwnedProcess {
    param($State, [switch]$RequireCommandLine)
    if ($script:Live -and $script:OwnershipMatches) { return $script:Process }
    return $null
}

function Get-Process {
    param([int]$Id, $ErrorAction)
    if ($script:Live) { return $script:Process }
    return $null
}

function Stop-Process {
    param([int]$Id, [switch]$Force, $ErrorAction)
    $script:ForceObserved = [bool]$Force
    switch ($script:Mode) {
        "gone" {
            $script:Live = $false
            throw (New-ProbeError -Id "NoProcessFoundForGivenId,Microsoft.PowerShell.Commands.StopProcessCommand" -Category ObjectNotFound)
        }
        "pid-reused" {
            $script:OwnershipMatches = $false
            throw (New-ProbeError -Id "NoProcessFoundForGivenId,Microsoft.PowerShell.Commands.StopProcessCommand" -Category ObjectNotFound)
        }
        "owned-still-live" {
            throw (New-ProbeError -Id "NoProcessFoundForGivenId,Microsoft.PowerShell.Commands.StopProcessCommand" -Category ObjectNotFound)
        }
        "access-denied" {
            throw (New-ProbeError -Id "CouldNotStopProcess,Microsoft.PowerShell.Commands.StopProcessCommand" -Category PermissionDenied)
        }
        default { throw "unexpected probe mode" }
    }
}
''' + tested_source + r'''

function Reset-Probe {
    param([Parameter(Mandatory = $true)][string]$Mode)
    $script:Live = $true
    $script:OwnershipMatches = $true
    $script:Mode = $Mode
    $script:ForceObserved = $false
}

foreach ($Force in @($false, $true)) {
    Reset-Probe -Mode "gone"
    $Sent = Send-OwnedProcessStop -State $script:State -Force:$Force
    if ($Sent -ne $false) { throw "A disappeared verified target was not idempotent." }
    if ($script:ForceObserved -ne $Force) { throw "The graceful/force signal selection was not preserved." }
}

foreach ($Mode in @("pid-reused", "owned-still-live", "access-denied")) {
    Reset-Probe -Mode $Mode
    $FailedClosed = $false
    try {
        $null = Send-OwnedProcessStop -State $script:State -Force
    }
    catch {
        $FailedClosed = $true
        if ($Mode -eq "pid-reused" -and $_.Exception.Message -notmatch "reused") {
            throw "PID reuse did not retain an explicit refusal: $($_.Exception.Message)"
        }
        if ($Mode -eq "access-denied" -and $_.FullyQualifiedErrorId -notmatch "CouldNotStopProcess") {
            throw "Access denied was replaced or swallowed: $($_.FullyQualifiedErrorId)"
        }
    }
    if (-not $FailedClosed) { throw "Security failure '$Mode' was swallowed." }
}

Write-Output "GMAT_STOP_RACE_OK"
'''

    with tempfile.TemporaryDirectory(prefix="cde2-gmat-stop-race-") as temporary:
        probe = Path(temporary) / "gmat-stop-race.ps1"
        probe.write_text(probe_source, encoding="utf-8", newline="\n")
        for host in hosts:
            completed = _run_powershell(host, probe)
            detail = completed.stdout + completed.stderr
            assert completed.returncode == 0, f"{Path(host).name}: {detail}"
            assert "GMAT_STOP_RACE_OK" in detail, f"{Path(host).name}: {detail}"
