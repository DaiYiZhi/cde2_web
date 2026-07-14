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
    if (Test-Path -LiteralPath (Join-Path $WorkspaceRoot "cde2_operator")) {
        Get-ChildItem -LiteralPath (Join-Path $WorkspaceRoot "cde2_operator") -Filter "*.py" -File -Recurse
    }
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

$OperatorTests = @(
    Get-ChildItem -LiteralPath $WorkspaceRoot -Filter "test_operator_*.py" -File |
        Sort-Object FullName
)
foreach ($TestFile in $OperatorTests) {
    Invoke-Checked $TestFile.Name { & $Python $TestFile.FullName }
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
