param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [string]$CondaExe = "",
    [string]$EnvironmentName = "cde2-gmat-worker",
    [string]$EnvironmentPrefix = "",
    [string]$HostAddress = "127.0.0.1",
    [ValidateRange(1, 65535)]
    [int]$Port = 8791,
    [string]$GmatDir = "",
    [string]$GmatRelease = "R2026a",
    [string]$TokenFile = ""
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$ProjectParent = Split-Path -Parent $WorkspaceRoot

if ([string]::IsNullOrWhiteSpace($EnvironmentPrefix)) {
    $EnvironmentPrefix = Join-Path $ProjectParent "runtime-config\conda-envs\$EnvironmentName"
}
$EnvironmentPrefix = [System.IO.Path]::GetFullPath($EnvironmentPrefix)
$workspaceWithSeparator = [System.IO.Path]::GetFullPath($WorkspaceRoot).TrimEnd('\') + '\'
if ($EnvironmentPrefix.StartsWith($workspaceWithSeparator, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "The GMAT worker Conda environment must live outside the checkout: $EnvironmentPrefix"
}
if ($EnvironmentPrefix.IndexOf("\OneDrive\", [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
    throw "The GMAT worker Conda environment must not live in OneDrive: $EnvironmentPrefix"
}

if ($HostAddress -ne "127.0.0.1" -and $HostAddress -ne "::1") {
    throw "GMAT bridge is loopback-only; -HostAddress must be 127.0.0.1 or ::1."
}

if ([string]::IsNullOrWhiteSpace($Python) -and [string]::IsNullOrWhiteSpace($CondaExe)) {
    $CondaCommand = Get-Command conda.exe -ErrorAction SilentlyContinue
    if ($CondaCommand) {
        $CondaExe = $CondaCommand.Source
    } else {
        $CondaCandidates = @(
            (Join-Path $env:USERPROFILE "anaconda3\Scripts\conda.exe"),
            (Join-Path $env:USERPROFILE "miniconda3\Scripts\conda.exe"),
            (Join-Path $env:LOCALAPPDATA "miniconda3\Scripts\conda.exe")
        )
        $CondaExe = $CondaCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
}
if ([string]::IsNullOrWhiteSpace($Python) -and (-not $CondaExe -or -not (Test-Path -LiteralPath $CondaExe))) {
    throw "Official Anaconda/Miniconda conda.exe was not found. Run setup_gmat_worker.ps1 or pass -CondaExe."
}

if ([string]::IsNullOrWhiteSpace($GmatDir)) {
    $GmatDir = Join-Path $WorkspaceRoot "third_party\gmat\$GmatRelease"
}
if ([string]::IsNullOrWhiteSpace($TokenFile)) {
    $TokenFile = Join-Path $ProjectParent "runtime-config\gmat-bridge.token"
}

$TokenParent = Split-Path -Parent $TokenFile
New-Item -ItemType Directory -Force -Path $TokenParent | Out-Null
if (-not (Test-Path -LiteralPath $TokenFile)) {
    $Bytes = New-Object byte[] 32
    $Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $Rng.GetBytes($Bytes)
    }
    finally {
        $Rng.Dispose()
    }
    $Token = -join ($Bytes | ForEach-Object { $_.ToString("x2") })
    Set-Content -LiteralPath $TokenFile -Value $Token -Encoding Ascii -NoNewline
}

$CurrentIdentity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$IdentityReference = [System.Security.Principal.NTAccount]::new($CurrentIdentity)
$TokenAcl = [System.Security.AccessControl.FileSecurity]::new()
$TokenAcl.SetOwner($IdentityReference)
$TokenAcl.SetAccessRuleProtection($true, $false)
$TokenRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
    $IdentityReference,
    [System.Security.AccessControl.FileSystemRights]::FullControl,
    [System.Security.AccessControl.AccessControlType]::Allow
)
$TokenAcl.AddAccessRule($TokenRule)
Set-Acl -LiteralPath $TokenFile -AclObject $TokenAcl

$BridgeScript = Join-Path $WorkspaceRoot "scripts\run_gmat_bridge.py"
if ($Python) {
    Write-Host "[gmat-bridge] Python: $Python"
} else {
    Write-Host "[gmat-bridge] Conda environment: $EnvironmentPrefix"
}
Write-Host "[gmat-bridge] Endpoint: http://$HostAddress`:$Port/api/gmat/v1"
Write-Host "[gmat-bridge] GMAT: $GmatDir"
Write-Host "[gmat-bridge] Token file: $TokenFile"

$PythonProbe = "import sys, aiohttp, numpy; assert sys.version_info[:2] == (3, 11), sys.version; print(sys.executable); print(sys.version)"
if ($Python) {
    & $Python -c $PythonProbe
    if ($LASTEXITCODE -ne 0) {
        throw "GMAT bridge requires Python 3.11 with aiohttp and numpy."
    }
    & $Python $BridgeScript `
        --host $HostAddress `
        --port $Port `
        --gmat-dir $GmatDir `
        --gmat-release $GmatRelease `
        --token-file $TokenFile
} else {
    & $CondaExe run --prefix $EnvironmentPrefix python -c $PythonProbe
    if ($LASTEXITCODE -ne 0) {
        throw "Conda environment '$EnvironmentPrefix' must provide Python 3.11, aiohttp, and numpy."
    }
    & $CondaExe run --no-capture-output --prefix $EnvironmentPrefix python $BridgeScript `
        --host $HostAddress `
        --port $Port `
        --gmat-dir $GmatDir `
        --gmat-release $GmatRelease `
        --token-file $TokenFile
}
exit $LASTEXITCODE
