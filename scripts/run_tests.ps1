[CmdletBinding()]
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [switch]$Full
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path

if (-not [string]::IsNullOrWhiteSpace($Python)) {
    throw "-Python is no longer supported. Tests must run in Debian WSL with the cde2-wsl environment."
}

$Arguments = @("test", "--config", $Config)
if ($Full) {
    $Arguments += "--full"
}

$WslRunner = Join-Path $WorkspaceRoot "tools\wsl-run.ps1"
& $WslRunner -WorkspaceRoot $WorkspaceRoot -DevArguments $Arguments
if ($LASTEXITCODE -ne 0) {
    throw "WSL tests failed with exit code $LASTEXITCODE"
}
