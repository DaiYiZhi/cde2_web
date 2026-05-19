param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [switch]$Full
)

$ErrorActionPreference = "Stop"

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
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

$consumerCandidates = @(
    (Join-Path $WorkspaceRoot "temp\build\jolt-consumer\$Config\JoltConsumer.exe"),
    (Join-Path $WorkspaceRoot "out\build\jolt-consumer\$Config\JoltConsumer.exe")
)
$consumer = $consumerCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if ($consumer) {
    $env:CDE2_JOLT_CONSUMER = $consumer
}

Write-Host "[tests] Python: $Python"
if ($consumer) {
    Write-Host "[tests] JoltConsumer: $consumer"
}
& $Python -m py_compile `
    (Join-Path $WorkspaceRoot "rebound_ephemeris.py") `
    (Join-Path $WorkspaceRoot "rebound_unreal_bridge.py") `
    (Join-Path $WorkspaceRoot "test_rebound_ephemeris.py") `
    (Join-Path $WorkspaceRoot "test_rebound_unreal_bridge.py") `
    (Join-Path $WorkspaceRoot "test_rebound_unreal_bridge_tcp.py")

& $Python (Join-Path $WorkspaceRoot "test_rebound_ephemeris.py")
& $Python (Join-Path $WorkspaceRoot "test_rebound_unreal_bridge.py")
& $Python (Join-Path $WorkspaceRoot "test_rebound_unreal_bridge_tcp.py")

if ($Full) {
    & $Python (Join-Path $WorkspaceRoot "test_binary_protocol.py")
    if ($consumer) {
        & $Python (Join-Path $WorkspaceRoot "test_e2e_tcp.py")
    }
    else {
        Write-Warning "[tests] Skipping test_e2e_tcp.py because JoltConsumer.exe was not found in temp\build or out\build for $Config."
    }
}

Write-Host "[tests] Completed."
