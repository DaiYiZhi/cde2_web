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

$GitCommand = Get-Command git.exe -ErrorAction SilentlyContinue
if (-not $GitCommand) {
    throw "git.exe is required to verify the Windows GMAT worker checkout."
}

function Invoke-GitChecked {
    param([string[]]$Arguments)

    $StdoutPath = [System.IO.Path]::GetTempFileName()
    $StderrPath = [System.IO.Path]::GetTempFileName()
    try {
        $GitProcess = Start-Process `
            -FilePath $GitCommand.Source `
            -ArgumentList $Arguments `
            -RedirectStandardOutput $StdoutPath `
            -RedirectStandardError $StderrPath `
            -NoNewWindow `
            -Wait `
            -PassThru
        if ($GitProcess.ExitCode -ne 0) {
            $GitError = [System.IO.File]::ReadAllText($StderrPath).Trim()
            if ([string]::IsNullOrWhiteSpace($GitError)) {
                $GitError = "git.exe exited with status $($GitProcess.ExitCode)"
            }
            throw $GitError
        }
        return [System.IO.File]::ReadAllText($StdoutPath)
    }
    finally {
        Remove-Item -LiteralPath $StdoutPath, $StderrPath -Force -ErrorAction SilentlyContinue
    }
}

$QuotedWorkspaceRoot = '"' + $WorkspaceRoot.Replace('"', '\"') + '"'
try {
    $GitStatusText = Invoke-GitChecked @(
        "-C", $QuotedWorkspaceRoot, "status", "--porcelain=v1", "--untracked-files=normal"
    )
}
catch {
    throw "Could not verify the Windows GMAT worker checkout status: $($_.Exception.Message)"
}
$GitStatus = @($GitStatusText -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
if ($GitStatus.Count -ne 0) {
    throw "The Windows GMAT worker checkout is dirty. Commit/fetch a clean worker revision before starting."
}
try {
    $SourceCommit = (Invoke-GitChecked @("-C", $QuotedWorkspaceRoot, "rev-parse", "HEAD")).Trim()
}
catch {
    throw "Could not determine the Windows GMAT worker source commit: $($_.Exception.Message)"
}
if ([string]::IsNullOrWhiteSpace($SourceCommit)) {
    throw "Could not determine the Windows GMAT worker source commit."
}
Write-Host "[gmat-bridge] Source commit: $SourceCommit"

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
$IcaclsPath = Join-Path $env:SystemRoot "System32\icacls.exe"
if (-not (Test-Path -LiteralPath $IcaclsPath)) {
    throw "Windows icacls.exe was not found: $IcaclsPath"
}
$QuotedTokenFile = '"' + $TokenFile.Replace('"', '\"') + '"'
$QuotedGrant = '"' + ($CurrentIdentity + ":(F)").Replace('"', '\"') + '"'
$AclProcess = Start-Process `
    -FilePath $IcaclsPath `
    -ArgumentList @($QuotedTokenFile, "/inheritance:r", "/grant:r", $QuotedGrant) `
    -NoNewWindow `
    -Wait `
    -PassThru
if ($AclProcess.ExitCode -ne 0) {
    throw "Could not restrict the GMAT bridge token ACL (icacls exit $($AclProcess.ExitCode))."
}
$TokenAcl = Get-Acl -LiteralPath $TokenFile
$TokenRules = @($TokenAcl.Access)
$ExpectedRights = [System.Security.AccessControl.FileSystemRights]::FullControl
if (
    -not $TokenAcl.AreAccessRulesProtected `
    -or $TokenRules.Count -ne 1 `
    -or $TokenRules[0].IdentityReference.Value -ne $CurrentIdentity `
    -or $TokenRules[0].AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow `
    -or $TokenRules[0].IsInherited `
    -or (($TokenRules[0].FileSystemRights -band $ExpectedRights) -ne $ExpectedRights)
)
{
    throw "GMAT bridge token ACL verification failed; expected only $CurrentIdentity with FullControl."
}

$BridgeScript = Join-Path $WorkspaceRoot "scripts\run_gmat_bridge.py"
if ($Python) {
    Write-Host "[gmat-bridge] Python: $Python"
    $WorkerPython = $Python
} else {
    Write-Host "[gmat-bridge] Conda environment: $EnvironmentPrefix"
    $WorkerPython = Join-Path $EnvironmentPrefix "python.exe"
}
Write-Host "[gmat-bridge] Endpoint: http://$HostAddress`:$Port/api/gmat/v1"
Write-Host "[gmat-bridge] GMAT: $GmatDir"
Write-Host "[gmat-bridge] Token file: $TokenFile"

if (-not (Test-Path -LiteralPath $WorkerPython)) {
    throw "GMAT bridge Python was not found: $WorkerPython"
}
$PythonProbe = "sys=__import__('sys');__import__('aiohttp');__import__('numpy');print(sys.executable);print(sys.version);sys.exit(sys.version_info[:2]!=(3,11))"
$ProbeProcess = Start-Process -FilePath $WorkerPython -ArgumentList @("-c", $PythonProbe) -NoNewWindow -Wait -PassThru
if ($ProbeProcess.ExitCode -ne 0) {
    throw "GMAT bridge requires Python 3.11 with aiohttp and numpy."
}

$BridgeArguments = @(
    $BridgeScript,
    "--host", $HostAddress,
    "--port", [string]$Port,
    "--gmat-dir", $GmatDir,
    "--gmat-release", $GmatRelease,
    "--token-file", $TokenFile
)
$BridgeProcess = Start-Process `
    -FilePath $WorkerPython `
    -ArgumentList $BridgeArguments `
    -WorkingDirectory $WorkspaceRoot `
    -NoNewWindow `
    -Wait `
    -PassThru
exit $BridgeProcess.ExitCode
