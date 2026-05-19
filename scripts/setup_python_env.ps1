param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [switch]$WithReboundX
)

$ErrorActionPreference = "Stop"

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$VenvDir = Join-Path $WorkspaceRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if ([string]::IsNullOrWhiteSpace($Python)) {
    $CondaPython = Join-Path $WorkspaceRoot ".conda\python.exe"
    $Python = if (Test-Path -LiteralPath $CondaPython) { $CondaPython } else { "python" }
}

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "[setup-python] Creating virtual environment: $VenvDir"
    & $Python -m venv $VenvDir
}

if (-not (Test-Path -LiteralPath $VenvPython)) {
    throw "Python virtual environment was not created: $VenvPython"
}

Write-Host "[setup-python] Python: $VenvPython"
& $VenvPython -m pip install --upgrade pip setuptools wheel
& $VenvPython -m pip install pytest numpy

Write-Host "[setup-python] Installing REBOUND from source"
& $VenvPython -m pip install -e (Join-Path $WorkspaceRoot "rebound-main")

if ($WithReboundX) {
    Write-Host "[setup-python] Installing REBOUNDx from source"
    & $VenvPython -m pip install -e (Join-Path $WorkspaceRoot "reboundx-main")
}
else {
    Write-Host "[setup-python] Skipping REBOUNDx; pass -WithReboundX to enable it."
}

& $VenvPython -c "import rebound; print('[setup-python] REBOUND', rebound.__version__, rebound.__file__)"
