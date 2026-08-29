[CmdletBinding()]
param(
    [string]$WorkspaceRoot = "",
    [string]$Distro = $env:CDE2_WSL_DISTRO,
    [string]$WslUser = $env:CDE2_WSL_USER,
    [string]$StateRoot = $env:CDE2_WSL_STATE_ROOT,
    [string]$InstallRoot = $env:CDE2_WSL_INSTALL_ROOT,
    [string]$CondaBase = $(
        if (-not [string]::IsNullOrWhiteSpace($env:CDE2_WSL_CONDA_BASE)) {
            $env:CDE2_WSL_CONDA_BASE
        }
        else {
            $env:CDE2_CONDA_BASE
        }
    ),
    [string]$CondaPrefix = $env:CDE2_WSL_CONDA_PREFIX,
    [string]$Config = $(
        if (-not [string]::IsNullOrWhiteSpace($env:CDE2_BUILD_CONFIG)) {
            $env:CDE2_BUILD_CONFIG
        }
        else {
            "Release"
        }
    ),
    [string]$EncodedDevArguments = "",
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [AllowEmptyString()]
    [string[]]$DevArguments = @()
)

$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($WorkspaceRoot)) {
    $WorkspaceRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
}
if (-not [string]::IsNullOrWhiteSpace($EncodedDevArguments)) {
    if ($DevArguments.Count -ne 0) {
        throw "Use either EncodedDevArguments or DevArguments, not both."
    }
    try {
        $DecodedJson = [Text.Encoding]::UTF8.GetString(
            [Convert]::FromBase64String($EncodedDevArguments)
        )
        $DecodedValues = $DecodedJson | ConvertFrom-Json
        if ($DecodedValues -is [string] -or $DecodedValues -isnot [System.Collections.IEnumerable]) {
            throw "decoded JSON is not an array"
        }
        $DecodedList = New-Object System.Collections.Generic.List[string]
        foreach ($DecodedValue in $DecodedValues) {
            if ($null -eq $DecodedValue -or $DecodedValue -isnot [string]) {
                throw "decoded JSON array must contain only strings"
            }
            $DecodedList.Add([string]$DecodedValue)
        }
        $DevArguments = @($DecodedList)
    }
    catch {
        throw "EncodedDevArguments must be Base64-encoded UTF-8 JSON string array: $($_.Exception.Message)"
    }
}
if ($null -eq $DevArguments -or $DevArguments.Count -eq 0) {
    throw "DevArguments must contain at least one tools/build/dev.py command."
}
if ($Config -notin @("Debug", "Release", "Distribution")) {
    throw "Config must be Debug, Release, or Distribution; got: $Config"
}

function ConvertTo-WslPath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$WindowsPath,
        [Parameter(Mandatory = $true)]
        [System.Management.Automation.ApplicationInfo]$WslCommand,
        [string]$Distro = "",
        [string]$WslUser = ""
    )

    $ResolvedPath = (Resolve-Path -LiteralPath $WindowsPath -ErrorAction Stop).ProviderPath
    if ($ResolvedPath -notmatch '^[A-Za-z]:\\') {
        throw "WorkspaceRoot must be a local Windows drive path: $ResolvedPath"
    }
    $Arguments = @()
    if (-not [string]::IsNullOrWhiteSpace($Distro)) {
        $Arguments += @("-d", $Distro)
    }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) {
        $Arguments += @("-u", $WslUser)
    }
    # wsl.exe's legacy argv bridge consumes backslashes. A drive-qualified
    # Windows path with forward slashes is still native to wslpath and survives
    # both Windows PowerShell 5.1 and modern PowerShell argument joining.
    $WslInputPath = $ResolvedPath.Replace('\', '/')
    $Arguments += @("--", "wslpath", "-a", "-u", $WslInputPath)
    $Output = @(& $WslCommand.Source @Arguments)
    $ExitCode = $LASTEXITCODE
    $Lines = @($Output | ForEach-Object { ([string]$_).Trim() } | Where-Object { $_ })
    if ($ExitCode -ne 0 -or $Lines.Count -ne 1 -or -not $Lines[0].StartsWith("/")) {
        throw "The selected WSL instance could not translate WorkspaceRoot '$ResolvedPath' (exit $ExitCode)."
    }
    return $Lines[0]
}

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot -ErrorAction Stop).ProviderPath
if (-not (Test-Path -LiteralPath (Join-Path $WorkspaceRoot "tools\build\dev.py") -PathType Leaf)) {
    throw "tools/build/dev.py was not found under WorkspaceRoot: $WorkspaceRoot"
}

$WslCommand = Get-Command wsl.exe -ErrorAction Stop
$LinuxWorkspaceRoot = ConvertTo-WslPath `
    -WindowsPath $WorkspaceRoot `
    -WslCommand $WslCommand `
    -Distro $Distro `
    -WslUser $WslUser
$EncodeUtf8 = {
    param([string]$Value)
    "b$([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value)))"
}
$EncodedWorkspace = & $EncodeUtf8 $LinuxWorkspaceRoot
$EncodedStateRoot = & $EncodeUtf8 $StateRoot
$EncodedInstallRoot = & $EncodeUtf8 $InstallRoot
$EncodedCondaBase = & $EncodeUtf8 $CondaBase
$EncodedCondaPrefix = & $EncodeUtf8 $CondaPrefix
$EncodedConfig = & $EncodeUtf8 $Config
$EncodedDistro = & $EncodeUtf8 $Distro
$EncodedWslUser = & $EncodeUtf8 $WslUser
$EncodedArguments = @($DevArguments | ForEach-Object { & $EncodeUtf8 $_ })
$LinuxRunner = "$LinuxWorkspaceRoot/tools/wsl/dev.sh"

$WslArguments = @()
if (-not [string]::IsNullOrWhiteSpace($Distro)) {
    $WslArguments += @("-d", $Distro)
}
if (-not [string]::IsNullOrWhiteSpace($WslUser)) {
    $WslArguments += @("-u", $WslUser)
}
$WslArguments += @(
    "--",
    "bash", $LinuxRunner,
    $EncodedWorkspace,
    $EncodedStateRoot,
    $EncodedInstallRoot,
    $EncodedCondaBase,
    $EncodedCondaPrefix,
    $EncodedConfig,
    $EncodedDistro,
    $EncodedWslUser
)
$WslArguments += $EncodedArguments

& $WslCommand.Source @WslArguments
$WslExitCode = $LASTEXITCODE
if ($WslExitCode -ne 0) {
    throw "[wsl-run] WSL command failed with exit code $WslExitCode"
}
