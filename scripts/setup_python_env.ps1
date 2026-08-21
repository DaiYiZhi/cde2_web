[CmdletBinding()]
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [switch]$WithReboundX
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path

if (-not [string]::IsNullOrWhiteSpace($Python)) {
    throw "-Python is no longer supported. Python dependencies must be managed inside Debian WSL's cde2-wsl environment."
}

if (-not $WithReboundX) {
    Write-Host "[setup-python] The canonical bootstrap installs both REBOUND and REBOUNDx in cde2-wsl."
}

$WslRunner = Join-Path $WorkspaceRoot "tools\wsl-run.ps1"
& $WslRunner -WorkspaceRoot $WorkspaceRoot -DevArguments @("bootstrap-python")
if ($LASTEXITCODE -ne 0) {
    throw "WSL Python bootstrap failed with exit code $LASTEXITCODE"
}
