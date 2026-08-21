[CmdletBinding()]
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Version = (Get-Date -Format "yyyyMMdd-HHmmss"),
    [string]$PackageRoot = ""
)

$ErrorActionPreference = "Stop"

function ConvertTo-WslMountPath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$WindowsPath
    )

    $AbsolutePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($WindowsPath)
    if ($AbsolutePath -notmatch '^(?<drive>[A-Za-z]):\\(?<tail>.*)$') {
        throw "PackageRoot must be a local Windows drive path: $AbsolutePath"
    }

    $Drive = $Matches['drive'].ToLowerInvariant()
    $Tail = $Matches['tail'].Replace('\', '/').TrimStart('/')
    if ([string]::IsNullOrEmpty($Tail)) {
        return "/mnt/$Drive"
    }
    return "/mnt/$Drive/$Tail"
}

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$Arguments = @(
    "exec", "--",
    "python", "scripts/package_source.py",
    "--version", $Version
)
if (-not [string]::IsNullOrWhiteSpace($PackageRoot)) {
    $Arguments += @(
        "--package-root",
        (ConvertTo-WslMountPath -WindowsPath $PackageRoot)
    )
}

$WslRunner = Join-Path $WorkspaceRoot "tools\wsl-run.ps1"
& $WslRunner -WorkspaceRoot $WorkspaceRoot -DevArguments $Arguments
if ($LASTEXITCODE -ne 0) {
    throw "WSL source packaging failed with exit code $LASTEXITCODE"
}
