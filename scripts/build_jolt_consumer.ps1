[CmdletBinding()]
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Debug",
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path

if (-not [string]::IsNullOrWhiteSpace($Python)) {
    throw "-Python is no longer supported. JoltConsumer must be built by Debian WSL in the cde2-wsl environment."
}

$WslRunner = Join-Path $WorkspaceRoot "tools\wsl-run.ps1"
& $WslRunner -WorkspaceRoot $WorkspaceRoot -DevArguments @(
    "build-jolt",
    "--config", $Config
)
if ($LASTEXITCODE -ne 0) {
    throw "JoltConsumer WSL build failed with exit code $LASTEXITCODE"
}
