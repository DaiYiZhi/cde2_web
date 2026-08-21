[CmdletBinding()]
param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [Parameter(Mandatory = $true, Position = 0, ValueFromRemainingArguments = $true)]
    [AllowEmptyString()]
    [string[]]$DevArguments
)

$ErrorActionPreference = "Stop"
if ($null -eq $DevArguments -or $DevArguments.Count -eq 0) {
    throw "DevArguments must contain at least one scripts/dev.py command."
}

function ConvertTo-WslMountPath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$WindowsPath
    )

    $ResolvedPath = (Resolve-Path -LiteralPath $WindowsPath -ErrorAction Stop).ProviderPath
    if ($ResolvedPath -notmatch '^(?<drive>[A-Za-z]):\\(?<tail>.*)$') {
        throw "WorkspaceRoot must be a local Windows drive path: $ResolvedPath"
    }

    $Drive = $Matches['drive'].ToLowerInvariant()
    $Tail = $Matches['tail'].Replace('\', '/').TrimStart('/')
    if ([string]::IsNullOrEmpty($Tail)) {
        return "/mnt/$Drive"
    }
    return "/mnt/$Drive/$Tail"
}

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot -ErrorAction Stop).ProviderPath
if (-not (Test-Path -LiteralPath (Join-Path $WorkspaceRoot "scripts\dev.py") -PathType Leaf)) {
    throw "scripts/dev.py was not found under WorkspaceRoot: $WorkspaceRoot"
}

$LinuxWorkspaceRoot = ConvertTo-WslMountPath -WindowsPath $WorkspaceRoot
$WslCommand = Get-Command wsl.exe -ErrorAction Stop
$EncodeUtf8 = {
    param([string]$Value)
    "b$([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value)))"
}
$EncodedWorkspace = & $EncodeUtf8 $LinuxWorkspaceRoot
$EncodedArguments = @($DevArguments | ForEach-Object { & $EncodeUtf8 $_ })
$LinuxRunner = "$LinuxWorkspaceRoot/tools/wsl-dev.sh"

$WslArguments = @(
    "-d", "Debian",
    "-u", "codexdev",
    "--",
    "bash", $LinuxRunner,
    $EncodedWorkspace
)
$WslArguments += $EncodedArguments

& $WslCommand.Source @WslArguments
$WslExitCode = $LASTEXITCODE
if ($WslExitCode -ne 0) {
    [Console]::Error.WriteLine("[wsl-run] Debian command failed with exit code $WslExitCode")
}
exit $WslExitCode
