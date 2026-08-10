param(
    [string]$CondaExe = "",
    [string]$EnvironmentName = "cde2-gmat-worker"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not $CondaExe) {
    $command = Get-Command conda.exe -ErrorAction SilentlyContinue
    if ($command) {
        $CondaExe = $command.Source
    } else {
        $candidates = @(
            (Join-Path $env:USERPROFILE "anaconda3\Scripts\conda.exe"),
            (Join-Path $env:USERPROFILE "miniconda3\Scripts\conda.exe"),
            (Join-Path $env:LOCALAPPDATA "miniconda3\Scripts\conda.exe")
        )
        $CondaExe = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
}
if (-not $CondaExe -or -not (Test-Path -LiteralPath $CondaExe)) {
    throw "Official Anaconda/Miniconda conda.exe was not found. Install it under the current user or pass -CondaExe."
}

# Use an explicit conda-forge-only solve.  This avoids silently mixing
# defaults into the worker and does not accept repository terms on the user's
# behalf.
$packages = @(
    "python=3.11",
    "pip>=25,<27",
    "setuptools>=75",
    "wheel>=0.45",
    "aiohttp>=3.9",
    "numpy",
    "pytest>=8"
)
& $CondaExe create --name $EnvironmentName --yes --override-channels --channel conda-forge @packages
if ($LASTEXITCODE -ne 0) {
    throw "Failed to create Conda environment '$EnvironmentName'."
}

& $CondaExe run --name $EnvironmentName python -c "import sys, aiohttp, numpy; assert sys.version_info[:2] == (3, 11); print(sys.executable); print(sys.version); print('aiohttp', aiohttp.__version__); print('numpy', numpy.__version__)"
if ($LASTEXITCODE -ne 0) {
    throw "Conda environment '$EnvironmentName' failed its Python 3.11 import check."
}

Push-Location $root
try {
    & $CondaExe run --name $EnvironmentName python scripts/download_gmat.py --check
    if ($LASTEXITCODE -ne 0) {
        throw "GMAT runtime validation failed. Copy R2026a into third_party\gmat\R2026a before starting the worker."
    }
} finally {
    Pop-Location
}

Write-Host "GMAT worker environment '$EnvironmentName' is ready."
