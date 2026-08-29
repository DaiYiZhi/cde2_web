[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("doctor", "build", "start", "stop", "test", "sync-token")]
    [string]$Action,
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..\..").Path,
    [string]$SourceDigest = "",
    [string]$GmatSource = "",
    [string]$Distro = $env:CDE2_WSL_DISTRO,
    [string]$WslUser = $env:CDE2_WSL_USER,
    [string]$AppRoot = "",
    [string]$CondaExe = "",
    [string]$HostAddress = "127.0.0.1",
    [ValidateRange(1, 65535)]
    [int]$Port = 8791,
    [ValidateRange(0, 2147483647)]
    [int]$ExpectedPid = 0,
    [switch]$Force,
    [switch]$SkipWslTokenSync,
    [string]$ResultFile = ""
)

$ErrorActionPreference = "Stop"
$env:PYTHONDONTWRITEBYTECODE = "1"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot -ErrorAction Stop).ProviderPath
$Distro = if ([string]::IsNullOrWhiteSpace($Distro)) { "" } else { $Distro.Trim() }
$WslUser = if ([string]::IsNullOrWhiteSpace($WslUser)) { "" } else { $WslUser.Trim() }
if ([string]::IsNullOrWhiteSpace($AppRoot)) {
    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw "LOCALAPPDATA is required unless -AppRoot is supplied."
    }
    $AppRoot = Join-Path $env:LOCALAPPDATA "CDE2"
}
$AppRoot = [System.IO.Path]::GetFullPath($AppRoot)
$DownloadsRoot = Join-Path $AppRoot "downloads"
$GmatRoot = Join-Path $AppRoot "gmat\R2026a"
$EnvironmentPrefix = Join-Path $AppRoot "envs\gmat-worker"
$WorkersRoot = Join-Path $AppRoot "workers"
$ConfigRoot = Join-Path $AppRoot "config"
$TokenFile = Join-Path $ConfigRoot "gmat-bridge.token"
$RunRoot = Join-Path $AppRoot "run"
$StateFile = Join-Path $RunRoot "gmat-worker.json"
$StateMutationLockFile = Join-Path $RunRoot "gmat-worker.state.lock"
$LogsRoot = Join-Path $AppRoot "logs"
$GmatManeuverTempRoot = Join-Path $AppRoot "temp\gmat-maneuver"
$StdoutLog = Join-Path $LogsRoot "gmat-worker.stdout.log"
$StderrLog = Join-Path $LogsRoot "gmat-worker.stderr.log"
$BridgeLog = Join-Path $LogsRoot "gmat-bridge.log"
$ManifestPath = Join-Path $WorkspaceRoot "third_party\gmat\R2026a.manifest.json"
$EnvironmentFile = Join-Path $WorkspaceRoot "config\environments\environment-gmat-worker.yml"
$LockFile = Join-Path $WorkspaceRoot "config\environments\conda-lock-win-64.txt"
$DownloadScript = Join-Path $WorkspaceRoot "tools\gmat\download_gmat.py"
$WorkerScript = Join-Path $WorkspaceRoot "tools\gmat\gmat_worker.py"
$SourceDigestScript = Join-Path $WorkspaceRoot "tools\build\source_digest.py"
$WslTokenSyncScript = Join-Path $WorkspaceRoot "tools\wsl\token-sync.sh"
$WorkerPython = Join-Path $EnvironmentPrefix "python.exe"
$EndpointHost = if ($HostAddress -eq "::1") { "[::1]" } else { $HostAddress }
$Endpoint = "http://$EndpointHost`:$Port/api/gmat/v1"

if ($HostAddress -ne "127.0.0.1" -and $HostAddress -ne "::1") {
    throw "GMAT bridge is loopback-only; -HostAddress must be 127.0.0.1 or ::1."
}

function Write-Cde2WorkerResult {
    param(
        [Parameter(Mandatory = $true)]$Payload,
        [ValidateRange(2, 32)][int]$Depth = 8
    )

    $Json = $Payload | ConvertTo-Json -Depth $Depth -Compress
    if (-not [string]::IsNullOrWhiteSpace($ResultFile)) {
        if (-not [IO.Path]::IsPathRooted($ResultFile)) {
            throw "GMAT worker ResultFile must be an absolute Windows path."
        }
        $ResultRoot = [IO.Path]::GetFullPath((Join-Path $AppRoot "temp\process-capture")).TrimEnd('\', '/')
        $ResultPath = [IO.Path]::GetFullPath($ResultFile)
        if (-not $ResultPath.StartsWith($ResultRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
            throw "GMAT worker ResultFile must be inside the user-local process-capture directory."
        }
        New-Item -ItemType Directory -Force -Path $ResultRoot | Out-Null
        if (Test-Path -LiteralPath $ResultPath) {
            throw "Refusing to overwrite an existing GMAT worker result file: $ResultPath"
        }
        $Temporary = Join-Path $ResultRoot ("." + [IO.Path]::GetFileName($ResultPath) + "." + [Guid]::NewGuid().ToString("N") + ".tmp")
        try {
            [IO.File]::WriteAllText($Temporary, $Json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
            [IO.File]::Move($Temporary, $ResultPath)
        }
        finally {
            Remove-Item -LiteralPath $Temporary -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Output $Json
}

function Invoke-CheckedNative {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [string]$Failure = "Native command failed"
    )
    & $FilePath @Arguments
    $Code = $LASTEXITCODE
    if ($Code -ne 0) {
        throw "$Failure (exit $Code)"
    }
}

function Invoke-CapturedNative {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [string]$Failure = "Native command failed"
    )
    $Output = @(& $FilePath @Arguments)
    $Code = $LASTEXITCODE
    if ($Code -ne 0) {
        throw "$Failure (exit $Code)"
    }
    return ($Output -join "`n").Trim()
}

function Resolve-CondaExecutable {
    if (-not [string]::IsNullOrWhiteSpace($script:CondaExe)) {
        $Resolved = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($script:CondaExe)
        if (-not (Test-Path -LiteralPath $Resolved -PathType Leaf)) {
            throw "Conda executable was not found: $Resolved"
        }
        return $Resolved
    }
    $Command = Get-Command conda.exe -ErrorAction SilentlyContinue
    if ($Command) {
        return $Command.Source
    }
    $Candidates = @()
    if (-not [string]::IsNullOrWhiteSpace($env:ProgramData)) {
        $Candidates += Join-Path $env:ProgramData "anaconda3\Scripts\conda.exe"
        $Candidates += Join-Path $env:ProgramData "miniconda3\Scripts\conda.exe"
    }
    if (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        $Candidates += Join-Path $env:USERPROFILE "anaconda3\Scripts\conda.exe"
        $Candidates += Join-Path $env:USERPROFILE "miniconda3\Scripts\conda.exe"
    }
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $Candidates += Join-Path $env:LOCALAPPDATA "miniconda3\Scripts\conda.exe"
    }
    $Found = $Candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (-not $Found) {
        throw "Official Anaconda/Miniconda conda.exe was not found."
    }
    return $Found
}

function Get-EnvironmentBootstrapCommand {
    $ResolvedConda = "conda"
    try {
        $ResolvedConda = Resolve-CondaExecutable
    }
    catch {
        # Keep a portable command name in the remediation text when Conda is not discoverable.
    }
    return ('& "{0}" create --prefix "{1}" --file "{2}"' -f $ResolvedConda, $EnvironmentPrefix, $LockFile)
}

function Assert-WorkerPython {
    if (-not (Test-Path -LiteralPath $LockFile -PathType Leaf)) {
        throw "The authoritative GMAT worker Conda lock was not found: $LockFile"
    }
    $BootstrapCommand = Get-EnvironmentBootstrapCommand
    if (-not (Test-Path -LiteralPath $WorkerPython -PathType Leaf)) {
        throw "GMAT worker Python was not found: $WorkerPython. Bootstrap the environment once from the exact win-64 lock:`n$BootstrapCommand"
    }
    $Probe = "import sys;__import__('aiohttp');__import__('numpy');raise SystemExit(sys.version_info[:2]!=(3,11))"
    try {
        Invoke-CheckedNative -FilePath $WorkerPython -Arguments @("-c", $Probe) -Failure "GMAT worker Python 3.11/import probe failed"
    }
    catch {
        throw "The existing GMAT worker environment is invalid. Recreate it from the exact win-64 lock:`n$BootstrapCommand`n$($_.Exception.Message)"
    }
}

function Resolve-SourceDigest {
    if (-not [string]::IsNullOrWhiteSpace($script:SourceDigest)) {
        $Requested = $script:SourceDigest.Trim().ToLowerInvariant()
        if ($Requested -notmatch '^[0-9a-f]{64}$') {
            throw "SourceDigest must be exactly 64 lowercase hexadecimal characters."
        }
        return $Requested
    }
    if (-not (Test-Path -LiteralPath $SourceDigestScript -PathType Leaf)) {
        throw "Source digest script was not found: $SourceDigestScript"
    }
    $Actual = Invoke-CapturedNative `
        -FilePath $WorkerPython `
        -Arguments @($SourceDigestScript, "--root", $WorkspaceRoot, "--kind", "runtime", "--digest-only") `
        -Failure "Could not compute the authoritative source digest"
    $Actual = $Actual.Trim().ToLowerInvariant()
    if ($Actual -notmatch '^[0-9a-f]{64}$') {
        throw "The authoritative source digest tool returned an invalid value."
    }
    if ($Actual -notmatch '^[0-9a-f]{64}$') {
        throw "SourceDigest must be exactly 64 lowercase hexadecimal characters."
    }
    return $Actual
}

function Get-WorkerDirectory {
    param([Parameter(Mandatory = $true)][string]$Digest)
    return Join-Path $WorkersRoot $Digest
}

function Test-SameWindowsPath {
    param(
        [Parameter(Mandatory = $true)][string]$Left,
        [Parameter(Mandatory = $true)][string]$Right
    )
    try {
        $NormalizedLeft = [IO.Path]::GetFullPath($Left).TrimEnd('\', '/')
        $NormalizedRight = [IO.Path]::GetFullPath($Right).TrimEnd('\', '/')
        return $NormalizedLeft.Equals($NormalizedRight, [StringComparison]::OrdinalIgnoreCase)
    }
    catch {
        return $false
    }
}

function Ensure-TokenAcl {
    New-Item -ItemType Directory -Force -Path $ConfigRoot | Out-Null
    if (-not (Test-Path -LiteralPath $TokenFile -PathType Leaf)) {
        $Bytes = New-Object byte[] 32
        $Generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $Generator.GetBytes($Bytes)
        }
        finally {
            $Generator.Dispose()
        }
        $Token = -join ($Bytes | ForEach-Object { $_.ToString("x2") })
        [System.IO.File]::WriteAllText($TokenFile, $Token, [System.Text.Encoding]::ASCII)
        $Token = $null
    }
    $IcaclsPath = Join-Path $env:SystemRoot "System32\icacls.exe"
    if (-not (Test-Path -LiteralPath $IcaclsPath -PathType Leaf)) {
        throw "Windows icacls.exe was not found: $IcaclsPath"
    }
    $Identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & $IcaclsPath $TokenFile "/inheritance:r" "/grant:r" "${Identity}:(F)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not restrict the GMAT bridge token ACL (icacls exit $LASTEXITCODE)."
    }
    Assert-TokenAcl
}

function Assert-TokenAcl {
    if (-not (Test-Path -LiteralPath $TokenFile -PathType Leaf)) {
        throw "GMAT bridge token file was not found: $TokenFile"
    }
    $TokenText = [System.IO.File]::ReadAllText($TokenFile, [System.Text.Encoding]::ASCII)
    if ($TokenText.Length -lt 32 -or $TokenText.Contains("`r") -or $TokenText.Contains("`n")) {
        throw "GMAT bridge token file is invalid."
    }
    $TokenText = $null
    $Acl = Get-Acl -LiteralPath $TokenFile
    $Rules = @($Acl.Access)
    $Identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $ExpectedRights = [System.Security.AccessControl.FileSystemRights]::FullControl
    if (
        -not $Acl.AreAccessRulesProtected `
        -or $Rules.Count -ne 1 `
        -or $Rules[0].IdentityReference.Value -ne $Identity `
        -or $Rules[0].AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow `
        -or $Rules[0].IsInherited `
        -or (($Rules[0].FileSystemRights -band $ExpectedRights) -ne $ExpectedRights)
    ) {
        throw "GMAT bridge token ACL verification failed; expected only $Identity with FullControl."
    }
}

function Get-WslExecutable {
    $Wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if (-not $Wsl) {
        throw "wsl.exe was not found; use -SkipWslTokenSync only when WSL access is intentionally disabled."
    }
    return $Wsl.Source
}

function Get-WslTargetArguments {
    $Arguments = @()
    if (-not [string]::IsNullOrWhiteSpace($Distro)) {
        $Arguments += @("-d", $Distro)
    }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) {
        $Arguments += @("-u", $WslUser)
    }
    return $Arguments
}

function Get-WslSelection {
    if ($SkipWslTokenSync) {
        return [ordered]@{
            tokenSync = $false
            distro = $null
            user = $null
        }
    }
    $Wsl = Get-WslExecutable
    $Arguments = @(Get-WslTargetArguments)
    $Probe = @'
printf 'distro=%s\n' "${WSL_DISTRO_NAME:-}"
printf 'user=%s\n' "$(id -un)"
'@
    $Arguments += @("--", "sh", "-c", $Probe)
    $Output = Invoke-CapturedNative `
        -FilePath $Wsl `
        -Arguments $Arguments `
        -Failure "Could not resolve the selected WSL distribution and user"
    $DistroMatch = [regex]::Match($Output, '(?m)^distro=(.*)$')
    $UserMatch = [regex]::Match($Output, '(?m)^user=(.*)$')
    $ActualDistro = if ($DistroMatch.Success) { $DistroMatch.Groups[1].Value.Trim() } else { "" }
    $ActualUser = if ($UserMatch.Success) { $UserMatch.Groups[1].Value.Trim() } else { "" }
    if ([string]::IsNullOrWhiteSpace($ActualDistro) -or [string]::IsNullOrWhiteSpace($ActualUser)) {
        throw "WSL did not report the selected distribution and user."
    }
    return [ordered]@{
        tokenSync = $true
        distro = $ActualDistro
        user = $ActualUser
    }
}

function Sync-TokenToWsl {
    $Selection = Get-WslSelection
    if ($SkipWslTokenSync) {
        return $Selection
    }
    $Wsl = Get-WslExecutable
    if (-not (Test-Path -LiteralPath $WslTokenSyncScript -PathType Leaf)) {
        throw "WSL token sync helper was not found: $WslTokenSyncScript"
    }
    $TokenText = [System.IO.File]::ReadAllText($TokenFile, [System.Text.Encoding]::ASCII)
    $Arguments = @(Get-WslTargetArguments)
    # wsl.exe --cd asks the selected distribution to translate the Windows
    # directory, avoiding PowerShell/backslash quoting and custom automount
    # assumptions. The helper receives the secret only through stdin.
    $Arguments += @("--cd", $WorkspaceRoot, "--", "sh", "tools/wsl/token-sync.sh")
    $TokenText | & $Wsl @Arguments
    $Code = $LASTEXITCODE
    $TokenText = $null
    if ($Code -ne 0) {
        throw "Could not synchronize the GMAT bridge token to WSL through stdin (exit $Code)."
    }
    return $Selection
}

function Invoke-BridgeRequest {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("health", "version")][string]$Resource,
        [int]$TimeoutSec = 5
    )
    $TokenText = [System.IO.File]::ReadAllText($TokenFile, [System.Text.Encoding]::ASCII)
    try {
        return Invoke-RestMethod `
            -Method Get `
            -Uri "$Endpoint/$Resource" `
            -Headers @{ "X-CDE2-GMAT-Token" = $TokenText } `
            -TimeoutSec $TimeoutSec `
            -ErrorAction Stop
    }
    finally {
        $TokenText = $null
    }
}

function Test-LoopbackPort {
    $Client = [System.Net.Sockets.TcpClient]::new()
    try {
        $Connect = $Client.ConnectAsync($HostAddress, $Port)
        if (-not $Connect.Wait(300)) {
            return $false
        }
        return $Client.Connected
    }
    catch {
        return $false
    }
    finally {
        $Client.Dispose()
    }
}

function Read-State {
    if (-not (Test-Path -LiteralPath $StateFile -PathType Leaf)) {
        return $null
    }
    try {
        return Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    catch {
        throw "GMAT worker ownership state is invalid: $StateFile"
    }
}

function Invoke-WithStateMutationLock {
    param([Parameter(Mandatory = $true)][scriptblock]$Operation)

    New-Item -ItemType Directory -Force -Path $RunRoot | Out-Null
    $LockStream = $null
    $Deadline = [DateTime]::UtcNow.AddSeconds(15)
    while (-not $LockStream -and [DateTime]::UtcNow -lt $Deadline) {
        try {
            $LockStream = [System.IO.File]::Open(
                $StateMutationLockFile,
                [System.IO.FileMode]::OpenOrCreate,
                [System.IO.FileAccess]::ReadWrite,
                [System.IO.FileShare]::None
            )
        }
        catch [System.IO.IOException] {
            Start-Sleep -Milliseconds 50
        }
    }
    if (-not $LockStream) {
        throw "Timed out waiting for the GMAT worker ownership-state lock: $StateMutationLockFile"
    }
    try {
        & $Operation
    }
    finally {
        $LockStream.Dispose()
    }
}

function Write-State {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$State)
    Invoke-WithStateMutationLock -Operation {
        $Temporary = Join-Path $RunRoot (".gmat-worker-{0}.tmp" -f [Guid]::NewGuid().ToString("N"))
        try {
            [System.IO.File]::WriteAllText(
                $Temporary,
                (($State | ConvertTo-Json -Depth 6) + "`n"),
                (New-Object System.Text.UTF8Encoding($false))
            )
            Move-Item -LiteralPath $Temporary -Destination $StateFile -Force
        }
        finally {
            Remove-Item -LiteralPath $Temporary -Force -ErrorAction SilentlyContinue
        }
    }
}

function Get-OwnedProcess {
    param(
        [Parameter(Mandatory = $true)]$State,
        [switch]$RequireCommandLine
    )
    if (-not $State.owned -or -not $State.pid -or -not $State.startTimeFileTimeUtc) {
        return $null
    }
    $Process = Get-Process -Id ([int]$State.pid) -ErrorAction SilentlyContinue
    if (-not $Process) {
        return $null
    }
    if ($Process.StartTime.ToUniversalTime().ToFileTimeUtc() -ne [long]$State.startTimeFileTimeUtc) {
        return $null
    }
    try {
        $ExpectedPython = [System.IO.Path]::GetFullPath($WorkerPython)
        $ActualPython = [System.IO.Path]::GetFullPath($Process.Path)
        if (-not $ExpectedPython.Equals($ActualPython, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $null
        }
    }
    catch {
        return $null
    }
    if ($RequireCommandLine) {
        $Cim = Get-CimInstance Win32_Process -Filter "ProcessId = $($Process.Id)" -ErrorAction Stop
        $WorkerDirectory = [string]$State.workerDir
        if (-not $Cim.CommandLine -or -not $Cim.CommandLine.Contains($WorkerDirectory)) {
            return $null
        }
    }
    return $Process
}

function Test-OwnershipStateMatch {
    param(
        [Parameter(Mandatory = $true)]$Expected,
        [Parameter(Mandatory = $true)]$Actual
    )
    try {
        return (
            [bool]$Expected.owned -eq [bool]$Actual.owned `
            -and [int]$Expected.pid -eq [int]$Actual.pid `
            -and [long]$Expected.startTimeFileTimeUtc -eq [long]$Actual.startTimeFileTimeUtc `
            -and [string]$Expected.endpoint -eq [string]$Actual.endpoint `
            -and [string]$Expected.sourceDigest -eq [string]$Actual.sourceDigest `
            -and (Test-SameWindowsPath -Left ([string]$Expected.workspaceRoot) -Right ([string]$Actual.workspaceRoot)) `
            -and (Test-SameWindowsPath -Left ([string]$Expected.workerDir) -Right ([string]$Actual.workerDir))
        )
    }
    catch {
        return $false
    }
}

function Remove-OwnershipStateIfMatch {
    param([Parameter(Mandatory = $true)]$ExpectedState)

    return Invoke-WithStateMutationLock -Operation {
        $CurrentState = Read-State
        if (-not $CurrentState) {
            return $false
        }
        if (-not (Test-OwnershipStateMatch -Expected $ExpectedState -Actual $CurrentState)) {
            throw "Refusing to remove GMAT ownership state because its process identity changed while stopping."
        }
        try {
            Remove-Item -LiteralPath $StateFile -Force -ErrorAction Stop
            return $true
        }
        catch {
            if (-not (Test-Path -LiteralPath $StateFile -PathType Leaf)) {
                return $false
            }
            throw
        }
    }
}

function Test-StopProcessNotFoundError {
    param([Parameter(Mandatory = $true)][System.Management.Automation.ErrorRecord]$ErrorRecord)

    return (
        $ErrorRecord.CategoryInfo.Category -eq [System.Management.Automation.ErrorCategory]::ObjectNotFound `
        -and $ErrorRecord.FullyQualifiedErrorId.StartsWith(
            "NoProcessFoundForGivenId",
            [System.StringComparison]::OrdinalIgnoreCase
        )
    )
}

function Send-OwnedProcessStop {
    param(
        [Parameter(Mandatory = $true)]$State,
        [switch]$Force
    )

    # Revalidate immediately before every graceful or forced signal. A reused
    # PID must never inherit the previous worker's authority to be stopped.
    $OwnedProcess = Get-OwnedProcess -State $State -RequireCommandLine
    if (-not $OwnedProcess) {
        $LiveProcess = Get-Process -Id ([int]$State.pid) -ErrorAction SilentlyContinue
        if ($LiveProcess) {
            throw "Refusing to stop PID $($State.pid): ownership evidence changed before the stop signal."
        }
        return $false
    }
    try {
        Stop-Process -Id $OwnedProcess.Id -Force:$Force -ErrorAction Stop
        return $true
    }
    catch {
        $StopError = $_
        if (Test-StopProcessNotFoundError -ErrorRecord $StopError) {
            $LiveProcess = Get-Process -Id ([int]$State.pid) -ErrorAction SilentlyContinue
            if (-not $LiveProcess) {
                # Another verified owner (or natural shutdown) won the race.
                return $false
            }
            $StillOwned = Get-OwnedProcess -State $State -RequireCommandLine
            if (-not $StillOwned) {
                throw "Refusing to stop PID $($State.pid): the PID was reused after ownership validation."
            }
        }
        # PermissionDenied and every non-ObjectNotFound failure remain fatal.
        throw $StopError
    }
}

function Wait-OwnedProcessExit {
    param(
        [Parameter(Mandatory = $true)]$State,
        [Parameter(Mandatory = $true)][ValidateRange(1, 300)][int]$TimeoutSeconds
    )

    try {
        Wait-Process -Id ([int]$State.pid) -Timeout $TimeoutSeconds -ErrorAction Stop
        return $true
    }
    catch {
        $StillOwned = Get-OwnedProcess -State $State -RequireCommandLine
        if ($StillOwned) {
            return $false
        }
        $LiveProcess = Get-Process -Id ([int]$State.pid) -ErrorAction SilentlyContinue
        if ($LiveProcess) {
            throw "Refusing to continue GMAT shutdown: PID $($State.pid) no longer matches its ownership evidence."
        }
        return $true
    }
}

function Assert-WorkerPayload {
    param([Parameter(Mandatory = $true)][string]$Digest)
    $WorkerDirectory = Get-WorkerDirectory -Digest $Digest
    Invoke-CheckedNative `
        -FilePath $WorkerPython `
        -Arguments @(
            (Join-Path $WorkerDirectory "tools\gmat\gmat_worker.py"),
            "verify",
            "--worker-dir", $WorkerDirectory,
            "--source-digest", $Digest
        ) `
        -Failure "GMAT worker payload verification failed" | Out-Host
    return $WorkerDirectory
}

function Invoke-Doctor {
    Assert-WorkerPython
    $Digest = Resolve-SourceDigest
    $WorkerDirectory = Assert-WorkerPayload -Digest $Digest
    Invoke-CheckedNative `
        -FilePath $WorkerPython `
        -Arguments @(
            $DownloadScript,
            "--manifest", $ManifestPath,
            "--install-dir", $GmatRoot,
            "--python", $WorkerPython,
            "--check"
        ) `
        -Failure "GMAT R2026a runtime validation failed"
    Assert-TokenAcl
    $WslSelection = Get-WslSelection
    $Health = $null
    $Version = $null
    try {
        $Health = Invoke-BridgeRequest -Resource health -TimeoutSec 3
        $Version = Invoke-BridgeRequest -Resource version -TimeoutSec 3
    }
    catch {
        # An installed worker is healthy even when it has not been started.
    }
    [ordered]@{
        ok = $true
        action = "doctor"
        sourceDigest = $Digest
        workerDir = $WorkerDirectory
        gmatDir = $GmatRoot
        environmentPrefix = $EnvironmentPrefix
        endpoint = $Endpoint
        wsl = $WslSelection
        running = [bool]($Health -and $Health.ready)
        version = $Version
    } | ConvertTo-Json -Depth 8 -Compress
}

function Invoke-Build {
    New-Item -ItemType Directory -Force -Path $AppRoot, $DownloadsRoot, $WorkersRoot, $LogsRoot | Out-Null
    if (-not (Test-Path -LiteralPath $EnvironmentFile -PathType Leaf)) {
        throw "GMAT worker environment specification was not found: $EnvironmentFile"
    }
    Assert-WorkerPython

    $InstallArguments = @(
        $DownloadScript,
        "--manifest", $ManifestPath,
        "--downloads-dir", $DownloadsRoot,
        "--install-dir", $GmatRoot,
        "--python", $WorkerPython
    )
    if (-not [string]::IsNullOrWhiteSpace($GmatSource)) {
        $ResolvedSource = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($GmatSource)
        $InstallArguments += @("--gmat-source", $ResolvedSource)
    }
    if ($Force) {
        $InstallArguments += "--force"
    }
    Invoke-CheckedNative `
        -FilePath $WorkerPython `
        -Arguments $InstallArguments `
        -Failure "GMAT R2026a installation failed"

    $Digest = Resolve-SourceDigest
    $BuildArguments = @(
        $WorkerScript,
        "build",
        "--source-root", $WorkspaceRoot,
        "--workers-root", $WorkersRoot,
        "--source-digest", $Digest,
        "--gmat-dir", $GmatRoot,
        "--environment-prefix", $EnvironmentPrefix,
        "--python", $WorkerPython
    )
    if ($Force) {
        $BuildArguments += "--force"
    }
    $BuildJson = Invoke-CapturedNative `
        -FilePath $WorkerPython `
        -Arguments $BuildArguments `
        -Failure "Could not build the immutable GMAT worker payload"
    $Build = $BuildJson | ConvertFrom-Json
    if ($Build.sourceDigest -ne $Digest) {
        throw "Built worker source digest does not match the authoritative source digest."
    }
    Ensure-TokenAcl
    $WslSelection = Sync-TokenToWsl
    [ordered]@{
        ok = $true
        action = "build"
        sourceDigest = $Digest
        payloadDigest = $Build.payloadDigest
        workerDir = $Build.workerDir
        workerManifest = $Build.manifest
        gmatDir = $GmatRoot
        environmentPrefix = $EnvironmentPrefix
        tokenFile = $TokenFile
        wsl = $WslSelection
    } | ConvertTo-Json -Depth 6 -Compress
}

function Invoke-Start {
    Assert-WorkerPython
    $Digest = Resolve-SourceDigest
    $WorkerDirectory = Assert-WorkerPayload -Digest $Digest
    Invoke-CheckedNative `
        -FilePath $WorkerPython `
        -Arguments @(
            $DownloadScript,
            "--manifest", $ManifestPath,
            "--install-dir", $GmatRoot,
            "--python", $WorkerPython,
            "--check"
        ) `
        -Failure "GMAT R2026a runtime validation failed"
    Assert-TokenAcl
    $WslSelection = Sync-TokenToWsl

    $ExistingState = Read-State
    if ($ExistingState) {
        $ExistingProcess = Get-OwnedProcess -State $ExistingState
        if ($ExistingProcess) {
            $ExistingWorkspace = if ($ExistingState.PSObject.Properties.Name -contains "workspaceRoot") {
                [string]$ExistingState.workspaceRoot
            }
            else { "" }
            if (
                $ExistingState.sourceDigest -ne $Digest `
                -or $ExistingState.endpoint -ne $Endpoint `
                -or [string]::IsNullOrWhiteSpace($ExistingWorkspace) `
                -or -not (Test-SameWindowsPath -Left $ExistingWorkspace -Right $WorkspaceRoot)
            ) {
                throw "An owned GMAT worker is already running for a different checkout, source digest, or endpoint."
            }
            $Health = Invoke-BridgeRequest -Resource health -TimeoutSec 5
            $Version = Invoke-BridgeRequest -Resource version -TimeoutSec 5
            $WorkerManifest = Get-Content -LiteralPath (Join-Path $WorkerDirectory "worker-manifest.json") -Raw -Encoding UTF8 | ConvertFrom-Json
            if (
                -not $Health.ready `
                -or $Version.gmat_release -ne "R2026a" `
                -or $Version.protocol_version -ne "1" `
                -or $Version.source_commit -ne $WorkerManifest.sourceRevision `
                -or $Version.source_digest -ne $Digest
            ) {
                throw "The owned GMAT bridge is running but failed authenticated readiness, version, or source identity checks."
            }
            Write-Cde2WorkerResult -Payload ([ordered]@{
                ok = $true
                action = "start"
                alreadyRunning = $true
                owned = $true
                created = $false
                pid = $ExistingProcess.Id
                endpoint = $Endpoint
                sourceDigest = $Digest
                workerDir = $WorkerDirectory
                wsl = $WslSelection
                health = $Health
                version = $Version
            }) -Depth 8
            return
        }
        Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
    }

    # A bridge can have been launched by another compatible CDE2 checkout
    # process.  Reuse it only after authenticated health/version/source checks;
    # never create ownership state for a process this invocation did not start.
    $WorkerManifest = Get-Content -LiteralPath (Join-Path $WorkerDirectory "worker-manifest.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    try {
        $ExternalHealth = Invoke-BridgeRequest -Resource health -TimeoutSec 3
        $ExternalVersion = Invoke-BridgeRequest -Resource version -TimeoutSec 3
        if (
            -not $ExternalHealth.ready `
            -or $ExternalVersion.gmat_release -ne "R2026a" `
            -or $ExternalVersion.protocol_version -ne "1" `
            -or $ExternalVersion.source_commit -ne $WorkerManifest.sourceRevision `
            -or $ExternalVersion.source_digest -ne $Digest
        ) {
            throw "The existing authenticated GMAT bridge is incompatible with the current source worker."
        }
        Write-Cde2WorkerResult -Payload ([ordered]@{
            ok = $true
            action = "start"
            alreadyRunning = $true
            owned = $false
            created = $false
            endpoint = $Endpoint
            sourceDigest = $Digest
            workerDir = $WorkerDirectory
            wsl = $WslSelection
            health = $ExternalHealth
            version = $ExternalVersion
        }) -Depth 8
        return
    }
    catch {
        if (Test-LoopbackPort) {
            throw "Loopback port $Port is occupied by a process that could not be authenticated as the current CDE2 GMAT bridge. Refusing to replace or stop it."
        }
    }

    New-Item -ItemType Directory -Force -Path $RunRoot, $LogsRoot | Out-Null
    $PayloadEntry = Join-Path $WorkerDirectory "tools\gmat\gmat_worker.py"
    $Arguments = @(
        $PayloadEntry,
        "run",
        "--worker-dir", $WorkerDirectory,
        "--source-digest", $Digest,
        "--python", $WorkerPython,
        "--gmat-dir", $GmatRoot,
        "--token-file", $TokenFile,
        "--host", $HostAddress,
        "--port", [string]$Port,
        "--log-file", $BridgeLog
    )
    $QuotedArguments = @($Arguments | ForEach-Object {
        $Value = [string]$_
        if ($Value.Contains('"')) {
            throw "GMAT worker argument contains an unsupported quote character."
        }
        '"' + $Value + '"'
    }) -join ' '
    $Process = Start-Process `
        -FilePath $WorkerPython `
        -ArgumentList $QuotedArguments `
        -WorkingDirectory $WorkerDirectory `
        -RedirectStandardOutput $StdoutLog `
        -RedirectStandardError $StderrLog `
        -WindowStyle Hidden `
        -PassThru
    $Process.Refresh()
    $State = [ordered]@{
        schemaVersion = 1
        owned = $true
        pid = $Process.Id
        startTimeFileTimeUtc = $Process.StartTime.ToUniversalTime().ToFileTimeUtc()
        endpoint = $Endpoint
        sourceDigest = $Digest
        workspaceRoot = $WorkspaceRoot
        workerDir = $WorkerDirectory
        python = $WorkerPython
        gmatDir = $GmatRoot
        stdoutLog = $StdoutLog
        stderrLog = $StderrLog
    }
    Write-State -State $State

    $Health = $null
    $Version = $null
    $LastFailure = "bridge did not become ready"
    for ($Attempt = 0; $Attempt -lt 120; $Attempt++) {
        if ($Process.HasExited) {
            $LastFailure = "bridge process exited with status $($Process.ExitCode)"
            break
        }
        try {
            $Health = Invoke-BridgeRequest -Resource health -TimeoutSec 3
            if ($Health.ready) {
                $Version = Invoke-BridgeRequest -Resource version -TimeoutSec 3
                break
            }
            $LastFailure = "bridge health state is $($Health.state)"
        }
        catch {
            $LastFailure = $_.Exception.Message
        }
        Start-Sleep -Milliseconds 500
        $Process.Refresh()
    }
    if (
        -not $Health `
        -or -not $Health.ready `
        -or -not $Version `
        -or $Version.gmat_release -ne "R2026a" `
        -or $Version.protocol_version -ne "1" `
        -or $Version.source_commit -ne $WorkerManifest.sourceRevision `
        -or $Version.source_digest -ne $Digest
    ) {
        $Owned = Get-OwnedProcess -State $State -RequireCommandLine
        if ($Owned) {
            Stop-Process -Id $Owned.Id -Force
        }
        Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
        throw "GMAT bridge readiness/version verification failed: $LastFailure. See $StderrLog"
    }
    Write-Cde2WorkerResult -Payload ([ordered]@{
        ok = $true
        action = "start"
        alreadyRunning = $false
        owned = $true
        created = $true
        pid = $Process.Id
        endpoint = $Endpoint
        sourceDigest = $Digest
        workerDir = $WorkerDirectory
        wsl = $WslSelection
        health = $Health
        version = $Version
    }) -Depth 8
}

function Invoke-Stop {
    $State = Read-State
    if (-not $State) {
        [ordered]@{ ok = $true; action = "stop"; stopped = $false; owned = $false } | ConvertTo-Json -Compress
        return
    }
    $StateWorkspace = if ($State.PSObject.Properties.Name -contains "workspaceRoot") {
        [string]$State.workspaceRoot
    }
    else { "" }
    if (
        [string]::IsNullOrWhiteSpace($StateWorkspace) `
        -or -not (Test-SameWindowsPath -Left $StateWorkspace -Right $WorkspaceRoot)
    ) {
        throw "Refusing to stop GMAT: persisted ownership belongs to a different source checkout."
    }
    if ($ExpectedPid -gt 0 -and [int]$State.pid -ne $ExpectedPid) {
        throw "Refusing to stop GMAT: PID $($State.pid) is not the run lease PID $ExpectedPid."
    }
    if (
        -not [string]::IsNullOrWhiteSpace($SourceDigest) `
        -and [string]$State.sourceDigest -ne $SourceDigest.Trim().ToLowerInvariant()
    ) {
        throw "Refusing to stop GMAT: persisted source digest does not match this run lease."
    }
    $Process = Get-OwnedProcess -State $State -RequireCommandLine
    if (-not $Process) {
        $LiveProcess = Get-Process -Id ([int]$State.pid) -ErrorAction SilentlyContinue
        if ($LiveProcess) {
            throw "Refusing to stop PID $($State.pid): ownership evidence does not match the live process."
        }
        $StateRemoved = Remove-OwnershipStateIfMatch -ExpectedState $State
        [ordered]@{
            ok = $true
            action = "stop"
            stopped = $false
            owned = $true
            staleStateRemoved = [bool]$StateRemoved
            pid = $State.pid
        } | ConvertTo-Json -Compress
        return
    }
    $GracefulSignalSent = Send-OwnedProcessStop -State $State
    $Exited = if ($GracefulSignalSent) {
        Wait-OwnedProcessExit -State $State -TimeoutSeconds 15
    }
    else {
        $true
    }
    $ForceSignalSent = $false
    if (-not $Exited) {
        $ForceSignalSent = Send-OwnedProcessStop -State $State -Force
        $Exited = if ($ForceSignalSent) {
            Wait-OwnedProcessExit -State $State -TimeoutSeconds 5
        }
        else {
            $true
        }
        if (-not $Exited) {
            throw "Owned GMAT bridge PID $($State.pid) did not exit after the forced stop signal."
        }
    }
    $StateRemoved = Remove-OwnershipStateIfMatch -ExpectedState $State
    [ordered]@{
        ok = $true
        action = "stop"
        stopped = $true
        owned = $true
        pid = $Process.Id
        sourceDigest = $State.sourceDigest
        gracefulSignalSent = [bool]$GracefulSignalSent
        forceSignalSent = [bool]$ForceSignalSent
        stateRemoved = [bool]$StateRemoved
    } | ConvertTo-Json -Compress
}

function Invoke-SyncToken {
    Ensure-TokenAcl
    $WslSelection = Sync-TokenToWsl
    [ordered]@{
        ok = $true
        action = "sync-token"
        tokenFile = $TokenFile
        wsl = $WslSelection
    } | ConvertTo-Json -Depth 4 -Compress
}

function Invoke-Tests {
    Assert-WorkerPython
    $Digest = Resolve-SourceDigest
    $WorkerDirectory = Assert-WorkerPayload -Digest $Digest
    Assert-TokenAcl
    $WorkerManifest = Get-Content -LiteralPath (Join-Path $WorkerDirectory "worker-manifest.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $PreviousGmatDir = [Environment]::GetEnvironmentVariable("CDE2_GMAT_DIR", "Process")
    $PreviousManeuverTemp = [Environment]::GetEnvironmentVariable("CDE2_GMAT_MANEUVER_TEMP_DIR", "Process")
    $PreviousDontWriteBytecode = [Environment]::GetEnvironmentVariable("PYTHONDONTWRITEBYTECODE", "Process")
    $PreviousPythonPath = [Environment]::GetEnvironmentVariable("PYTHONPATH", "Process")
    try {
        New-Item -ItemType Directory -Force -Path $GmatManeuverTempRoot | Out-Null
        [Environment]::SetEnvironmentVariable("CDE2_GMAT_DIR", $GmatRoot, "Process")
        [Environment]::SetEnvironmentVariable(
            "CDE2_GMAT_MANEUVER_TEMP_DIR",
            $GmatManeuverTempRoot,
            "Process"
        )
        [Environment]::SetEnvironmentVariable("PYTHONDONTWRITEBYTECODE", "1", "Process")
        [Environment]::SetEnvironmentVariable(
            "PYTHONPATH",
            (@((Join-Path $WorkspaceRoot "src"), $WorkspaceRoot) -join [IO.Path]::PathSeparator),
            "Process"
        )
        Invoke-CheckedNative `
            -FilePath $WorkerPython `
            -Arguments @("-B", (Join-Path $WorkspaceRoot "tests\windows\test_gmat_bridge_runner.py"), "-v") `
            -Failure "Windows GMAT bridge runner tests failed"
        Invoke-CheckedNative `
            -FilePath $WorkerPython `
            -Arguments @("-B", (Join-Path $WorkspaceRoot "tests\windows\test_gmat_maneuver.py")) `
            -Failure "Direct Windows GMAT maneuver tests failed"
        Invoke-CheckedNative `
            -FilePath $WorkerPython `
            -Arguments @("-B", (Join-Path $WorkspaceRoot "tests\windows\test_gmat_distribution.py"), "-v") `
            -Failure "GMAT distribution tests failed"
        Invoke-CheckedNative `
            -FilePath $WorkerPython `
            -Arguments @("-B", (Join-Path $WorkspaceRoot "tests\windows\test_gmat_runtime_setup.py"), "-v") `
            -Failure "Windows GMAT runtime configuration tests failed"
        Invoke-CheckedNative `
            -FilePath $WorkerPython `
            -Arguments @(
                "-B",
                (Join-Path $WorkerDirectory "tools\gmat\gmat_smoke.py"),
                "--endpoint", $Endpoint,
                "--token-file", $TokenFile,
                "--expected-source-revision", [string]$WorkerManifest.sourceRevision
                "--expected-source-digest", $Digest
            ) `
            -Failure "Authenticated GMAT health/version/future/finite-burn smoke failed"
    }
    finally {
        [Environment]::SetEnvironmentVariable("CDE2_GMAT_DIR", $PreviousGmatDir, "Process")
        [Environment]::SetEnvironmentVariable(
            "CDE2_GMAT_MANEUVER_TEMP_DIR",
            $PreviousManeuverTemp,
            "Process"
        )
        [Environment]::SetEnvironmentVariable(
            "PYTHONDONTWRITEBYTECODE",
            $PreviousDontWriteBytecode,
            "Process"
        )
        [Environment]::SetEnvironmentVariable("PYTHONPATH", $PreviousPythonPath, "Process")
    }
    [ordered]@{
        ok = $true
        action = "test"
        sourceDigest = $Digest
        workerDir = $WorkerDirectory
        authenticatedSmoke = $true
    } | ConvertTo-Json -Compress
}

switch ($Action) {
    "doctor" { Invoke-Doctor }
    "build" { Invoke-Build }
    "start" { Invoke-Start }
    "stop" { Invoke-Stop }
    "test" { Invoke-Tests }
    "sync-token" { Invoke-SyncToken }
}
