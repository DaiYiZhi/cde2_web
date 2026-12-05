[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet("doctor", "build", "test", "start", "stop", "package", "version")]
    [string]$Action,

    [string]$Distro = "",
    [string]$WslUser = "",
    [string]$StateRoot = "",
    [string]$InstallRoot = "",
    [string]$DataRoot = "",
    [string]$TempRoot = "",
    [string]$EphemerisRoot = "",

    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",

    [switch]$Quick,
    [ValidateSet("Standard", "Nightly")]
    [string]$OrbitalValidation = "",
    [ValidateRange(0.01, 480)]
    [double]$ValidationBudgetMinutes = 30,
    [switch]$NoBrowser
)

Set-StrictMode -Version 3.0
$ErrorActionPreference = "Stop"

$script:Cde2Root = (Resolve-Path -LiteralPath $PSScriptRoot -ErrorAction Stop).ProviderPath
$script:PowerShellExe = (Get-Process -Id $PID -ErrorAction Stop).Path
$script:LocalCde2Root = Join-Path $env:LOCALAPPDATA "CDE2"
$script:DoctorFailures = 0

function Resolve-Cde2WindowsRoot {
    param([Parameter(Mandatory = $true)][string]$Value)

    if (-not [IO.Path]::IsPathRooted($Value)) {
        $Value = Join-Path $script:Cde2Root $Value
    }
    return [IO.Path]::GetFullPath($Value)
}

function Test-Cde2WindowsPathContains {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Candidate
    )

    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
    $candidatePath = [IO.Path]::GetFullPath($Candidate).TrimEnd('\', '/')
    if ($rootPath.Equals($candidatePath, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    return $candidatePath.StartsWith(
        $rootPath + [IO.Path]::DirectorySeparatorChar,
        [StringComparison]::OrdinalIgnoreCase
    )
}

if (-not $PSBoundParameters.ContainsKey("Distro")) {
    $Distro = [string]$env:CDE2_WSL_DISTRO
}
if (-not $PSBoundParameters.ContainsKey("WslUser")) {
    $WslUser = [string]$env:CDE2_WSL_USER
}
if (-not $PSBoundParameters.ContainsKey("StateRoot")) {
    $StateRoot = [string]$env:CDE2_WSL_STATE_ROOT
}
if (-not $PSBoundParameters.ContainsKey("InstallRoot")) {
    $InstallRoot = [string]$env:CDE2_INSTALL_ROOT
}
if ([string]::IsNullOrWhiteSpace($InstallRoot)) {
    $InstallRoot = Join-Path (Split-Path -Parent $script:Cde2Root) "cde2_runtime"
}
$InstallRoot = Resolve-Cde2WindowsRoot -Value $InstallRoot
if (-not $PSBoundParameters.ContainsKey("DataRoot")) {
    $DataRoot = [string]$env:CDE2_DATA_ROOT
}
if ([string]::IsNullOrWhiteSpace($DataRoot)) {
    $DataRoot = Join-Path $InstallRoot "data"
}
$DataRoot = Resolve-Cde2WindowsRoot -Value $DataRoot
if (-not $PSBoundParameters.ContainsKey("TempRoot")) {
    $TempRoot = [string]$env:CDE2_TEMP_ROOT
}
if ([string]::IsNullOrWhiteSpace($TempRoot)) {
    $TempRoot = Join-Path $InstallRoot "temp"
}
$TempRoot = Resolve-Cde2WindowsRoot -Value $TempRoot
if (-not $PSBoundParameters.ContainsKey("EphemerisRoot")) {
    $EphemerisRoot = [string]$env:CDE2_EPHEMERIS_ROOT
}
if ([string]::IsNullOrWhiteSpace($EphemerisRoot)) {
    $EphemerisRoot = Join-Path $script:Cde2Root "third_party\ephemeris"
}
$EphemerisRoot = Resolve-Cde2WindowsRoot -Value $EphemerisRoot
if ($EphemerisRoot.StartsWith("\\")) {
    throw "CDE2 EphemerisRoot must be on a local Windows drive: $EphemerisRoot"
}
foreach ($externalRoot in @($InstallRoot, $DataRoot, $TempRoot)) {
    if (
        (Test-Cde2WindowsPathContains -Root $script:Cde2Root -Candidate $externalRoot) `
        -or (Test-Cde2WindowsPathContains -Root $externalRoot -Candidate $script:Cde2Root)
    ) {
        throw "CDE2 install/data/temp roots and the source checkout must not contain one another: source='$script:Cde2Root', external='$externalRoot'. Choose a repository-external local Windows path."
    }
}
if (-not $PSBoundParameters.ContainsKey("Config") -and -not [string]::IsNullOrWhiteSpace($env:CDE2_BUILD_CONFIG)) {
    if ($env:CDE2_BUILD_CONFIG -notin @("Debug", "Release", "Distribution")) {
        throw "CDE2_BUILD_CONFIG must be Debug, Release, or Distribution."
    }
    $Config = $env:CDE2_BUILD_CONFIG
}

if ($Quick -and $Action -ne "test") {
    throw "-Quick is valid only with 'test'."
}
if ($OrbitalValidation -and ($Action -ne "test" -or $Quick)) {
    throw "-OrbitalValidation requires 'test' without -Quick."
}
if ($PSBoundParameters.ContainsKey("ValidationBudgetMinutes") -and -not $OrbitalValidation) {
    throw "-ValidationBudgetMinutes requires -OrbitalValidation."
}
if ($OrbitalValidation -eq "Nightly" -and -not $PSBoundParameters.ContainsKey("ValidationBudgetMinutes")) {
    $ValidationBudgetMinutes = 360
}
if ($NoBrowser -and $Action -ne "start") {
    throw "-NoBrowser is valid only with 'start'."
}
if ($Action -eq "package" -and $Config -ne "Release") {
    throw "Source releases always use Release configuration; omit -Config or pass -Config Release."
}

function Get-ChildPowerShellArguments {
    param([Parameter(Mandatory = $true)][string]$ScriptPath)

    $arguments = @("-NoLogo", "-NoProfile")
    if ($script:PowerShellExe.EndsWith("powershell.exe", [StringComparison]::OrdinalIgnoreCase)) {
        $arguments += @("-ExecutionPolicy", "Bypass")
    }
    $arguments += @("-File", $ScriptPath)
    return $arguments
}

function Invoke-Cde2PowerShellFile {
    param(
        [Parameter(Mandatory = $true)][string]$ScriptPath,
        [string[]]$Arguments = @(),
        [switch]$Capture
    )

    $hostArguments = @(Get-ChildPowerShellArguments -ScriptPath $ScriptPath) + $Arguments
    if ($Capture) {
        # Do not capture a launcher through a live pipeline. A long-lived child
        # created by that launcher can inherit the pipe and keep this process
        # waiting for EOF after the launcher itself has exited. Redirect the
        # child PowerShell host to files and wait only for that direct process.
        $captureRoot = Join-Path $script:LocalCde2Root "temp\process-capture"
        New-Item -ItemType Directory -Force -Path $captureRoot | Out-Null
        $captureId = [Guid]::NewGuid().ToString("N")
        $stdoutPath = Join-Path $captureRoot "$captureId.stdout.log"
        $stderrPath = Join-Path $captureRoot "$captureId.stderr.log"
        $process = $null
        try {
            $commandLine = ($hostArguments | ForEach-Object {
                ConvertTo-Cde2ProcessArgument -Value ([string]$_)
            }) -join ' '
            $process = Start-Process `
                -FilePath $script:PowerShellExe `
                -ArgumentList $commandLine `
                -RedirectStandardOutput $stdoutPath `
                -RedirectStandardError $stderrPath `
                -WindowStyle Hidden `
                -PassThru
            # Windows PowerShell 5.1 can expose a null ExitCode for a
            # redirected Start-Process unless its Process handle is
            # materialized before waiting for the direct child to exit.
            $null = $process.Handle
            $process.WaitForExit()
            $process.Refresh()
            if (-not $process.HasExited) {
                throw "$([IO.Path]::GetFileName($ScriptPath)) did not exit after WaitForExit."
            }
            $exitCode = $process.ExitCode
            if ($null -eq $exitCode) {
                throw "$([IO.Path]::GetFileName($ScriptPath)) exited without an available exit code."
            }
            $exitCode = [int]$exitCode
            $captured = New-Object System.Collections.Generic.List[string]
            foreach ($path in @($stdoutPath, $stderrPath)) {
                if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
                Get-Content -LiteralPath $path -Encoding UTF8 | ForEach-Object {
                    $line = [string]$_
                    $captured.Add($line)
                    Write-Host $line
                }
            }
            if ($exitCode -ne 0) {
                throw "$([IO.Path]::GetFileName($ScriptPath)) failed with exit code $exitCode."
            }
            return @($captured)
        }
        finally {
            if ($process) { $process.Dispose() }
            foreach ($path in @($stdoutPath, $stderrPath)) {
                Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
            }
        }
    }

    & $script:PowerShellExe @hostArguments
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        throw "$([IO.Path]::GetFileName($ScriptPath)) failed with exit code $exitCode."
    }
}

function Get-WslRunnerArguments {
    param([Parameter(Mandatory = $true)][string[]]$DevArguments)

    $arguments = @("-WorkspaceRoot", $script:Cde2Root)
    if (-not [string]::IsNullOrWhiteSpace($Distro)) {
        $arguments += @("-Distro", $Distro)
    }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) {
        $arguments += @("-WslUser", $WslUser)
    }
    if (-not [string]::IsNullOrWhiteSpace($StateRoot)) {
        $arguments += @("-StateRoot", $StateRoot)
    }
    if (-not [string]::IsNullOrWhiteSpace($env:CDE2_WSL_INSTALL_ROOT)) {
        $arguments += @("-InstallRoot", [string]$env:CDE2_WSL_INSTALL_ROOT)
    }
    $devJson = ConvertTo-Json -InputObject @($DevArguments) -Compress
    $encodedDevArguments = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes($devJson)
    )
    $arguments += @(
        "-Config", $Config,
        "-EncodedDevArguments", $encodedDevArguments
    )
    return $arguments
}

function Invoke-WslDev {
    param(
        [Parameter(Mandatory = $true)][string[]]$DevArguments,
        [switch]$Capture
    )

    $runner = Join-Path $script:Cde2Root "tools\wsl\run.ps1"
    if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) {
        throw "WSL runner is missing: $runner"
    }
    $arguments = Get-WslRunnerArguments -DevArguments $DevArguments
    return Invoke-Cde2PowerShellFile -ScriptPath $runner -Arguments $arguments -Capture:$Capture
}

function Get-Cde2ContentDigest {
    param([ValidateSet("source", "runtime")][string]$Kind = "source")
    # Read-only query through the selected WSL environment; no source sync.
    $output = @(Invoke-WslDev -DevArguments @("source-digest", "--kind", $Kind) -Capture)
    $digest = Get-BuildOutputValue -Output $output -Name "source-digest"
    if ($digest -notmatch '^[0-9a-f]{64}$') { throw "Invalid content digest: $digest" }
    return $digest
}
function Get-Cde2SourceDigest { return Get-Cde2ContentDigest -Kind "source" }

function Get-Cde2RuntimeInputDigest { return Get-Cde2ContentDigest -Kind "runtime" }

function Get-BuildOutputValue {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string[]]$Output,
        [Parameter(Mandatory = $true)][string]$Name
    )

    $escaped = [Regex]::Escape($Name)
    foreach ($line in $Output) {
        if ($line -match "^\[build\]\s+$escaped\s*:\s*(.+?)\s*$") {
            return $Matches[1]
        }
    }
    return ""
}

function Copy-Cde2InstallationFile {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
        throw "Required runtime launcher file is missing: $Source"
    }
    $parent = Split-Path -Parent $Destination
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination
}

function Copy-Cde2InstallationTree {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
        throw "Required runtime launcher directory is missing: $Source"
    }
    $parent = Split-Path -Parent $Destination
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination -Recurse
}

function Move-Cde2FileAtomic {
    param(
        [Parameter(Mandatory = $true)][string]$TemporaryPath,
        [Parameter(Mandatory = $true)][string]$DestinationPath
    )

    $temporary = [IO.Path]::GetFullPath($TemporaryPath)
    $destination = [IO.Path]::GetFullPath($DestinationPath)
    if (-not (Test-Path -LiteralPath $temporary -PathType Leaf)) {
        throw "Atomic replacement input is missing: $temporary"
    }
    $temporaryParent = [IO.Path]::GetDirectoryName($temporary)
    $destinationParent = [IO.Path]::GetDirectoryName($destination)
    if (-not $temporaryParent.Equals($destinationParent, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Atomic replacement requires temporary and destination files in the same directory: '$temporary', '$destination'."
    }

    if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
        [IO.File]::Move($temporary, $destination)
        return
    }

    # Windows PowerShell 5.1 and current pwsh/.NET disagree on whether a null
    # File.Replace backup path is accepted.  Always use a unique, non-empty
    # same-directory backup so replacement remains atomic on both runtimes.
    $backup = Join-Path $destinationParent (
        "." + [IO.Path]::GetFileName($destination) + "." + [Guid]::NewGuid().ToString("N") + ".replace-backup"
    )
    $replaced = $false
    try {
        [IO.File]::Replace($temporary, $destination, $backup, $true)
        $replaced = $true
    }
    finally {
        # Delete only the backup created by this invocation, and only after
        # File.Replace has committed.  On failure it remains available for
        # recovery while the original destination is left atomically intact.
        if ($replaced -and (Test-Path -LiteralPath $backup -PathType Leaf)) {
            try {
                [IO.File]::Delete($backup)
            }
            catch {
                Write-Warning "Atomic replacement succeeded, but its private backup could not be removed: $backup"
            }
        }
    }
}

function Write-Cde2JsonAtomic {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)]$Payload
    )

    $parent = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    $temporary = Join-Path $parent ("." + [IO.Path]::GetFileName($Path) + "." + [Guid]::NewGuid().ToString("N") + ".tmp")
    try {
        $json = $Payload | ConvertTo-Json -Depth 32
        [IO.File]::WriteAllText($temporary, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
        Move-Cde2FileAtomic -TemporaryPath $temporary -DestinationPath $Path
    }
    finally {
        Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
    }
}

function Get-Cde2StringSha256 {
    param([Parameter(Mandatory = $true)][string]$Value)

    $hasher = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Value)
        return ([BitConverter]::ToString($hasher.ComputeHash($bytes))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $hasher.Dispose()
    }
}

function Assert-Cde2WindowsInstallationIntegrity {
    param([Parameter(Mandatory = $true)][string]$InstallationRoot)

    $root = (Resolve-Path -LiteralPath $InstallationRoot -ErrorAction Stop).ProviderPath.TrimEnd('\')
    $checksumsPath = Join-Path $root "SHA256SUMS"
    if (-not (Test-Path -LiteralPath $checksumsPath -PathType Leaf)) {
        throw "The runtime installation checksum manifest is missing: $checksumsPath"
    }
    $expected = @{}
    foreach ($line in [IO.File]::ReadAllLines($checksumsPath, [Text.Encoding]::UTF8)) {
        if ($line -notmatch '^([0-9a-fA-F]{64})  (.+)$') {
            throw "The runtime installation checksum manifest has an invalid line: $checksumsPath"
        }
        $expectedHash = $Matches[1].ToLowerInvariant()
        $relativeText = $Matches[2].Replace('/', '\')
        if (
            [IO.Path]::IsPathRooted($relativeText) `
            -or @($relativeText -split '[\\/]' | Where-Object { $_ -eq ".." }).Count -ne 0
        ) {
            throw "The runtime installation checksum manifest contains an unsafe path: $relativeText"
        }
        $candidate = [IO.Path]::GetFullPath((Join-Path $root $relativeText))
        if (-not (Test-Cde2WindowsPathContains -Root $root -Candidate $candidate)) {
            throw "The runtime installation checksum path escapes its installation: $relativeText"
        }
        $item = Get-Item -LiteralPath $candidate -Force -ErrorAction Stop
        if (-not $item.PSIsContainer -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) {
            $key = $candidate.Substring($root.Length).TrimStart('\').Replace('\', '/')
            if ($expected.ContainsKey($key)) {
                throw "The runtime installation checksum manifest contains a duplicate path: $key"
            }
            $expected[$key] = $expectedHash
        }
        else {
            throw "The runtime installation contains an unsafe checksum target: $candidate"
        }
    }
    $actual = @(
        Get-ChildItem -LiteralPath $root -File -Recurse -Force |
            Where-Object { $_.FullName -ne $checksumsPath }
    )
    if ($actual.Count -ne $expected.Count) {
        throw "The runtime installation has unmanifested or missing files: $root"
    }
    foreach ($item in $actual) {
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "The runtime installation contains a reparse-point file: $($item.FullName)"
        }
        $key = $item.FullName.Substring($root.Length).TrimStart('\').Replace('\', '/')
        if (-not $expected.ContainsKey($key)) {
            throw "The runtime installation contains an unmanifested file: $key"
        }
        $actualHash = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne [string]$expected[$key]) {
            throw "The runtime installation file does not match SHA256SUMS: $key"
        }
    }
}

function Install-Cde2WindowsRuntime {
    param(
        [Parameter(Mandatory = $true)][string]$SourceDigest,
        [Parameter(Mandatory = $true)][string]$RuntimeInputDigest,
        [Parameter(Mandatory = $true)][string]$RuntimeDigest,
        [Parameter(Mandatory = $true)][string]$WslInstallation,
        [Parameter(Mandatory = $true)][string]$WslRuntimeManifest,
        [Parameter(Mandatory = $true)][string]$WslRuntimeState,
        [Parameter(Mandatory = $true)][string]$ResolvedDistro,
        [Parameter(Mandatory = $true)][string]$ResolvedWslUser,
        [Parameter(Mandatory = $true)][string]$ResolvedCondaBase,
        [Parameter(Mandatory = $true)][string]$ResolvedCondaPrefix
    )

    foreach ($value in @($SourceDigest, $RuntimeInputDigest, $RuntimeDigest)) {
        if ($value -notmatch '^[0-9a-f]{64}$') { throw "Cannot install a runtime with an invalid digest: $value" }
    }
    $binding = [ordered]@{
        schema = "cde2.windows-host-binding.v2"
        sourceDigest = $SourceDigest
        runtimeInputDigest = $RuntimeInputDigest
        runtimeDigest = $RuntimeDigest
        config = $Config
        installRoot = $InstallRoot
        dataRoot = $DataRoot
        tempRoot = $TempRoot
        ephemerisRoot = $EphemerisRoot
        wsl = [ordered]@{
            distro = $ResolvedDistro
            user = $ResolvedWslUser
            payloadRoot = $WslInstallation
            stateRoot = $WslRuntimeState
            condaBase = $ResolvedCondaBase
            condaPrefix = $ResolvedCondaPrefix
        }
    }
    $bindingDigest = Get-Cde2StringSha256 -Value ($binding | ConvertTo-Json -Depth 16 -Compress)
    $configurationRoot = Join-Path $InstallRoot "installations\$Config"
    $runtimeRoot = Join-Path $configurationRoot $RuntimeDigest
    $destination = Join-Path $runtimeRoot $bindingDigest
    $recordPath = Join-Path $destination "installation.json"
    if (Test-Path -LiteralPath $recordPath -PathType Leaf) {
        $existing = Get-Content -LiteralPath $recordPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if (
            $existing.schema -ne "cde2.windows-installation.v2" `
            -or $existing.runtimeDigest -ne $RuntimeDigest `
            -or $existing.bindingDigest -ne $bindingDigest
        ) {
            throw "Existing runtime installation is inconsistent and will not be overwritten: $destination"
        }
        Assert-Cde2WindowsInstallationIntegrity -InstallationRoot $destination
    }
    else {
        New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null
        $stage = Join-Path $runtimeRoot ("." + $bindingDigest + ".staging-" + [Guid]::NewGuid().ToString("N"))
        try {
            New-Item -ItemType Directory -Path $stage | Out-Null
            $launcher = Join-Path $stage "launcher"
            Copy-Cde2InstallationFile `
                -Source (Join-Path $script:Cde2Root "tools\runtime\run.ps1") `
                -Destination (Join-Path $launcher "run.ps1")
            $runtimeManifestWindows = Convert-WslPathToWindows -LinuxPath $WslRuntimeManifest
            Copy-Cde2InstallationFile -Source $runtimeManifestWindows -Destination (Join-Path $stage "runtime-manifest.json")
            $record = [ordered]@{
                schema = "cde2.windows-installation.v2"
                bindingDigest = $bindingDigest
                runtimeDigest = $RuntimeDigest
                runtimeInputDigest = $RuntimeInputDigest
                sourceDigest = $SourceDigest
                config = $Config
                createdUtc = (Get-Date).ToUniversalTime().ToString("o")
                dataRoot = $DataRoot
                tempRoot = $TempRoot
                ephemerisRoot = $EphemerisRoot
                wsl = [ordered]@{
                    distro = $ResolvedDistro
                    user = $ResolvedWslUser
                    payloadRoot = $WslInstallation
                    stateRoot = $WslRuntimeState
                    condaBase = $ResolvedCondaBase
                    condaPrefix = $ResolvedCondaPrefix
                }
            }
            Write-Cde2JsonAtomic -Path (Join-Path $stage "installation.json") -Payload $record
            $checksumLines = Get-ChildItem -LiteralPath $stage -File -Recurse | Sort-Object FullName | ForEach-Object {
                $relative = $_.FullName.Substring($stage.Length).TrimStart('\').Replace('\', '/')
                $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
                "$hash  $relative"
            }
            [IO.File]::WriteAllLines((Join-Path $stage "SHA256SUMS"), $checksumLines, [Text.UTF8Encoding]::new($false))
            if (Test-Path -LiteralPath $destination) {
                throw "Immutable runtime destination appeared during installation: $destination"
            }
            [IO.Directory]::Move($stage, $destination)
            Assert-Cde2WindowsInstallationIntegrity -InstallationRoot $destination
        }
        finally {
            if ($stage -and (Test-Path -LiteralPath $stage -PathType Container)) {
                Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }

    New-Item -ItemType Directory -Force -Path $InstallRoot, $DataRoot, $TempRoot, $EphemerisRoot, (Join-Path $EphemerisRoot "kernels") | Out-Null
    $dispatcherSource = Join-Path $script:Cde2Root "tools\runtime\cde2-runtime.ps1"
    $dispatcherDestination = Join-Path $InstallRoot "cde2-runtime.ps1"
    $dispatcherTemporary = Join-Path $InstallRoot (".cde2-runtime." + [Guid]::NewGuid().ToString("N") + ".tmp")
    $dispatcherRollback = Join-Path $InstallRoot (".cde2-runtime." + [Guid]::NewGuid().ToString("N") + ".rollback")
    $dispatcherHadDestination = Test-Path -LiteralPath $dispatcherDestination -PathType Leaf
    $dispatcherChanged = $false
    $preserveDispatcherRollback = $false
    try {
        Copy-Item -LiteralPath $dispatcherSource -Destination $dispatcherTemporary
        if ($dispatcherHadDestination) {
            $sourceHash = (Get-FileHash -LiteralPath $dispatcherTemporary -Algorithm SHA256).Hash
            $destinationHash = (Get-FileHash -LiteralPath $dispatcherDestination -Algorithm SHA256).Hash
            if ($sourceHash -eq $destinationHash) {
                # The common repeat-build case already satisfies the hash in
                # current.json; avoid creating a needless consistency window.
                Remove-Item -LiteralPath $dispatcherTemporary -Force
            }
            else {
                Copy-Item -LiteralPath $dispatcherDestination -Destination $dispatcherRollback
                if ((Get-FileHash -LiteralPath $dispatcherRollback -Algorithm SHA256).Hash -ne $destinationHash) {
                    throw "Dispatcher rollback snapshot verification failed: $dispatcherRollback"
                }
                Move-Cde2FileAtomic -TemporaryPath $dispatcherTemporary -DestinationPath $dispatcherDestination
                $dispatcherChanged = $true
            }
        }
        else {
            Move-Cde2FileAtomic -TemporaryPath $dispatcherTemporary -DestinationPath $dispatcherDestination
            $dispatcherChanged = $true
        }

        $relativeRecord = $recordPath.Substring($InstallRoot.TrimEnd('\').Length).TrimStart('\').Replace('\', '/')
        $current = [ordered]@{
            schema = "cde2.current-installation.v1"
            config = $Config
            runtimeDigest = $RuntimeDigest
            bindingDigest = $bindingDigest
            installationRecord = $relativeRecord
            dispatcherSha256 = (Get-FileHash -LiteralPath $dispatcherDestination -Algorithm SHA256).Hash.ToLowerInvariant()
            updatedUtc = (Get-Date).ToUniversalTime().ToString("o")
        }
        Write-Cde2JsonAtomic -Path (Join-Path $InstallRoot "current.json") -Payload $current
    }
    catch {
        $selectionFailure = $_
        if ($dispatcherChanged) {
            try {
                if ($dispatcherHadDestination) {
                    if (-not (Test-Path -LiteralPath $dispatcherRollback -PathType Leaf)) {
                        throw "The verified dispatcher rollback snapshot is missing: $dispatcherRollback"
                    }
                    Move-Cde2FileAtomic -TemporaryPath $dispatcherRollback -DestinationPath $dispatcherDestination
                }
                else {
                    Remove-Item -LiteralPath $dispatcherDestination -Force -ErrorAction Stop
                }
            }
            catch {
                $preserveDispatcherRollback = $true
                throw "Windows runtime selection update failed ('$selectionFailure') and dispatcher rollback also failed ('$($_)'). The recovery snapshot was preserved at '$dispatcherRollback'."
            }
        }
        throw $selectionFailure
    }
    finally {
        Remove-Item -LiteralPath $dispatcherTemporary -Force -ErrorAction SilentlyContinue
        if (-not $preserveDispatcherRollback) {
            Remove-Item -LiteralPath $dispatcherRollback -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Host "[build] Windows runtime: $destination"
    Write-Host "[build] Runtime launcher: $dispatcherDestination"
    return $recordPath
}

function Write-OrchestratorBuildManifest {
    param(
        [Parameter(Mandatory = $true)][string]$SourceDigest,
        [Parameter(Mandatory = $true)][string]$RuntimeInputDigest,
        [Parameter(Mandatory = $true)][string]$RuntimeDigest,
        [Parameter(Mandatory = $true)][string]$WslManifestPath,
        [Parameter(Mandatory = $true)][string]$FrontendArtifact,
        [Parameter(Mandatory = $true)][string]$WslRuntimeState,
        [Parameter(Mandatory = $true)][string]$ResolvedDistro,
        [Parameter(Mandatory = $true)][string]$ResolvedWslUser,
        [Parameter(Mandatory = $true)][string]$ResolvedCondaBase,
        [Parameter(Mandatory = $true)][string]$ResolvedCondaPrefix,
        [Parameter(Mandatory = $true)][string]$InstallationRecord
    )

    $installationDirectory = Split-Path -Parent $InstallationRecord
    Assert-Cde2WindowsInstallationIntegrity -InstallationRoot $installationDirectory
    $dispatcherPath = Join-Path $InstallRoot "cde2-runtime.ps1"
    if (-not (Test-Path -LiteralPath $dispatcherPath -PathType Leaf)) {
        throw "The stable runtime dispatcher is missing after installation: $dispatcherPath"
    }
    $installationPayload = Get-Content -LiteralPath $InstallationRecord -Raw -Encoding UTF8 | ConvertFrom-Json
    $installedRuntimeManifest = Join-Path $installationDirectory "runtime-manifest.json"

    $bindingDigest = [string]$installationPayload.bindingDigest
    if ($bindingDigest -notmatch '^[0-9a-f]{64}$') {
        throw "The Windows installation record has an invalid host-binding digest."
    }
    $buildDirectory = Join-Path $script:LocalCde2Root "builds\$RuntimeDigest\$bindingDigest"
    New-Item -ItemType Directory -Force -Path $buildDirectory | Out-Null
    $manifestPath = Join-Path $buildDirectory "build-manifest.json"
    $manifest = [ordered]@{
        schema = "cde2.orchestrator-build.v3"
        sourceRoot = $script:Cde2Root
        sourceDigest = $SourceDigest
        runtimeInputDigest = $RuntimeInputDigest
        runtimeDigest = $RuntimeDigest
        config = $Config
        createdUtc = (Get-Date).ToUniversalTime().ToString("o")
        wsl = [ordered]@{
            distro = $ResolvedDistro
            user = $ResolvedWslUser
            payloadRoot = [string]$installationPayload.wsl.payloadRoot
            stateRoot = $WslRuntimeState
            condaBase = $ResolvedCondaBase
            condaPrefix = $ResolvedCondaPrefix
            manifestPath = $WslManifestPath
            runtimeManifestSha256 = (Get-FileHash -LiteralPath $installedRuntimeManifest -Algorithm SHA256).Hash.ToLowerInvariant()
            frontendArtifact = $FrontendArtifact
        }
        installation = [ordered]@{
            installRoot = $InstallRoot
            dataRoot = $DataRoot
            tempRoot = $TempRoot
            ephemerisRoot = $EphemerisRoot
            record = $InstallationRecord
            recordSha256 = (Get-FileHash -LiteralPath $InstallationRecord -Algorithm SHA256).Hash.ToLowerInvariant()
            checksums = (Join-Path $installationDirectory "SHA256SUMS")
            dispatcher = $dispatcherPath
            dispatcherSha256 = (Get-FileHash -LiteralPath $dispatcherPath -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    $temporary = "$manifestPath.tmp"
    $json = $manifest | ConvertTo-Json -Depth 16
    [IO.File]::WriteAllText($temporary, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $temporary -Destination $manifestPath -Force
    Write-Host "[build] orchestrator-manifest: $manifestPath"
    return $manifestPath
}

function Assert-OrchestratorBuildCurrent {
    param([switch]$SkipWslVerification)

    $currentPath = Join-Path $InstallRoot "current.json"
    if (-not (Test-Path -LiteralPath $currentPath -PathType Leaf)) {
        throw "No current $Config build manifest exists. Run: .\cde2.ps1 build -Config $Config"
    }
    $current = Get-Content -LiteralPath $currentPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($current.schema -ne "cde2.current-installation.v1" -or $current.config -ne $Config) {
        throw "The selected runtime installation uses a different configuration. Run: .\cde2.ps1 build -Config $Config"
    }
    $runtimeDigest = [string]$current.runtimeDigest
    $bindingDigest = [string]$current.bindingDigest
    if ($runtimeDigest -notmatch '^[0-9a-f]{64}$') {
        throw "The selected runtime has an invalid digest. Run: .\cde2.ps1 build -Config $Config"
    }
    if ($bindingDigest -notmatch '^[0-9a-f]{64}$') {
        throw "The selected runtime has an invalid host-binding digest. Run: .\cde2.ps1 build -Config $Config"
    }
    $manifestPath = Join-Path $script:LocalCde2Root "builds\$runtimeDigest\$bindingDigest\build-manifest.json"
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "The selected runtime has no orchestrator manifest. Run: .\cde2.ps1 build -Config $Config"
    }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.schema -ne "cde2.orchestrator-build.v3" -or
        $manifest.runtimeDigest -ne $runtimeDigest -or
        $manifest.config -ne $Config -or
        -not ([string]$manifest.sourceRoot).Equals($script:Cde2Root, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Build manifest is stale or uses a different configuration. Run: .\cde2.ps1 build -Config $Config"
    }
    $installationRecord = [string]$manifest.installation.record
    if (-not (Test-Path -LiteralPath $installationRecord -PathType Leaf)) {
        throw "The selected runtime installation record is missing. Run: .\cde2.ps1 build -Config $Config"
    }
    $recordHash = (Get-FileHash -LiteralPath $installationRecord -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($recordHash -ne [string]$manifest.installation.recordSha256) {
        throw "The runtime installation record was modified. Run: .\cde2.ps1 build -Config $Config"
    }
    $relativeRecord = ([string]$current.installationRecord).Replace('/', '\')
    if (
        [IO.Path]::IsPathRooted($relativeRecord) `
        -or @($relativeRecord -split '[\\/]' | Where-Object { $_ -eq ".." }).Count -ne 0
    ) {
        throw "The selected runtime installation path is unsafe. Run: .\cde2.ps1 build -Config $Config"
    }
    $selectedRecord = [IO.Path]::GetFullPath((Join-Path $InstallRoot $relativeRecord))
    if (
        -not (Test-Cde2WindowsPathContains -Root $InstallRoot -Candidate $selectedRecord) `
        -or -not $selectedRecord.Equals(
            [IO.Path]::GetFullPath($installationRecord),
            [StringComparison]::OrdinalIgnoreCase
        )
    ) {
        throw "current.json and the build manifest select different installations. Run: .\cde2.ps1 build -Config $Config"
    }
    $installationDirectory = Split-Path -Parent $installationRecord
    Assert-Cde2WindowsInstallationIntegrity -InstallationRoot $installationDirectory
    $record = Get-Content -LiteralPath $installationRecord -Raw -Encoding UTF8 | ConvertFrom-Json
    if (
        $record.schema -ne "cde2.windows-installation.v2" `
        -or $record.bindingDigest -ne $bindingDigest `
        -or $record.runtimeDigest -ne $runtimeDigest `
        -or $record.runtimeInputDigest -ne $manifest.runtimeInputDigest `
        -or $record.sourceDigest -ne $manifest.sourceDigest `
        -or $record.config -ne $Config `
        -or $record.dataRoot -ne $manifest.installation.dataRoot `
        -or $record.tempRoot -ne $manifest.installation.tempRoot `
        -or $record.ephemerisRoot -ne $manifest.installation.ephemerisRoot `
        -or $record.wsl.distro -ne $manifest.wsl.distro `
        -or $record.wsl.user -ne $manifest.wsl.user `
        -or $record.wsl.payloadRoot -ne $manifest.wsl.payloadRoot `
        -or $record.wsl.stateRoot -ne $manifest.wsl.stateRoot `
        -or $record.wsl.condaBase -ne $manifest.wsl.condaBase `
        -or $record.wsl.condaPrefix -ne $manifest.wsl.condaPrefix
    ) {
        throw "The runtime installation host binding does not match the build manifest. Run: .\cde2.ps1 build -Config $Config"
    }
    $runtimeManifestCopy = Join-Path $installationDirectory "runtime-manifest.json"
    $runtimeManifestHash = (Get-FileHash -LiteralPath $runtimeManifestCopy -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($runtimeManifestHash -ne [string]$manifest.wsl.runtimeManifestSha256) {
        throw "The installed WSL runtime manifest copy was modified. Run: .\cde2.ps1 build -Config $Config"
    }
    $dispatcherPath = [string]$manifest.installation.dispatcher
    if (-not (Test-Path -LiteralPath $dispatcherPath -PathType Leaf)) {
        throw "The stable runtime dispatcher is missing. Run: .\cde2.ps1 build -Config $Config"
    }
    $dispatcherHash = (Get-FileHash -LiteralPath $dispatcherPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($dispatcherHash -ne [string]$manifest.installation.dispatcherSha256) {
        throw "The stable runtime dispatcher was modified. Run: .\cde2.ps1 build -Config $Config"
    }
    if ($SkipWslVerification) {
        $runtimeInputDigest = Get-Cde2RuntimeInputDigest
    }
    else {
        # The live verifier derives both digests from its locked source snapshot.
        $verification = @(Invoke-WslDev -DevArguments @("verify-build", "--config", $Config) | ForEach-Object {
            Write-Host $_
            $_
        })
        $runtimeInputDigest = Get-BuildOutputValue -Output $verification -Name "runtime-input-digest"
        $verifiedRuntime = Get-BuildOutputValue -Output $verification -Name "runtime-digest"
        if ($verifiedRuntime -ne $runtimeDigest) {
            throw "WSL verified a different runtime than the selected installation. Run: .\cde2.ps1 build -Config $Config"
        }
    }
    if ($runtimeInputDigest -notmatch '^[0-9a-f]{64}$' -or $runtimeInputDigest -ne $manifest.runtimeInputDigest) {
        throw "The selected runtime does not match the current source. Run: .\cde2.ps1 build -Config $Config"
    }
    return $manifest
}

function Invoke-Cde2Build {
    $output = @(Invoke-WslDev -DevArguments @("build", "--config", $Config) -Capture)
    $sourceDigest = Get-BuildOutputValue -Output $output -Name "source-digest"
    $runtimeInputDigest = Get-BuildOutputValue -Output $output -Name "runtime-input-digest"
    $runtimeDigest = Get-BuildOutputValue -Output $output -Name "runtime-digest"
    $wslManifest = Get-BuildOutputValue -Output $output -Name "manifest"
    $frontendArtifact = Get-BuildOutputValue -Output $output -Name "frontend-artifact"
    $wslInstallation = Get-BuildOutputValue -Output $output -Name "runtime-installation"
    $wslRuntimeManifest = Get-BuildOutputValue -Output $output -Name "runtime-manifest"
    $wslRuntimeState = Get-BuildOutputValue -Output $output -Name "runtime-state-root"
    $resolvedDistro = Get-BuildOutputValue -Output $output -Name "wsl-distro"
    $resolvedWslUser = Get-BuildOutputValue -Output $output -Name "wsl-user"
    $resolvedCondaBase = Get-BuildOutputValue -Output $output -Name "conda-base"
    $resolvedCondaPrefix = Get-BuildOutputValue -Output $output -Name "conda-prefix"
    if (
        $runtimeDigest -notmatch '^[0-9a-f]{64}$' `
        -or [string]::IsNullOrWhiteSpace($wslManifest) `
        -or [string]::IsNullOrWhiteSpace($frontendArtifact) `
        -or [string]::IsNullOrWhiteSpace($wslInstallation) `
        -or [string]::IsNullOrWhiteSpace($wslRuntimeManifest) `
        -or [string]::IsNullOrWhiteSpace($wslRuntimeState) `
        -or [string]::IsNullOrWhiteSpace($resolvedDistro) `
        -or [string]::IsNullOrWhiteSpace($resolvedWslUser) `
        -or [string]::IsNullOrWhiteSpace($resolvedCondaBase) `
        -or [string]::IsNullOrWhiteSpace($resolvedCondaPrefix)
    ) {
        throw "WSL build did not report a complete runtime installation contract."
    }

    if ((Get-Cde2RuntimeInputDigest) -ne $runtimeInputDigest) {
        throw "Runtime inputs changed after the WSL build. Rerun: .\cde2.ps1 build -Config $Config"
    }
    $installationRecord = Install-Cde2WindowsRuntime `
        -SourceDigest $sourceDigest `
        -RuntimeInputDigest $runtimeInputDigest `
        -RuntimeDigest $runtimeDigest `
        -WslInstallation $wslInstallation `
        -WslRuntimeManifest $wslRuntimeManifest `
        -WslRuntimeState $wslRuntimeState `
        -ResolvedDistro $resolvedDistro `
        -ResolvedWslUser $resolvedWslUser `
        -ResolvedCondaBase $resolvedCondaBase `
        -ResolvedCondaPrefix $resolvedCondaPrefix
    Write-OrchestratorBuildManifest `
        -SourceDigest $sourceDigest `
        -RuntimeInputDigest $runtimeInputDigest `
        -RuntimeDigest $runtimeDigest `
        -WslManifestPath $wslManifest `
        -FrontendArtifact $frontendArtifact `
        -WslRuntimeState $wslRuntimeState `
        -ResolvedDistro $resolvedDistro `
        -ResolvedWslUser $resolvedWslUser `
        -ResolvedCondaBase $resolvedCondaBase `
        -ResolvedCondaPrefix $resolvedCondaPrefix `
        -InstallationRecord $installationRecord | Out-Null
}

function Add-DoctorCheck {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][bool]$Passed,
        [string]$Detail = "",
        [string]$Repair = "",
        [switch]$WarningOnly
    )

    $label = if ($Passed) { "PASS" } elseif ($WarningOnly) { "WARN" } else { "FAIL" }
    $color = if ($Passed) { "Green" } elseif ($WarningOnly) { "Yellow" } else { "Red" }
    Write-Host ("[{0}] {1}{2}" -f $label, $Name, $(if ($Detail) { ": $Detail" } else { "" })) -ForegroundColor $color
    if (-not $Passed) {
        if (-not $WarningOnly) { $script:DoctorFailures += 1 }
        if ($Repair) {
            Write-Host "       Fix: $Repair" -ForegroundColor Yellow
        }
    }
}

function Test-LocalTcpPort {
    param([int]$Port)

    $client = [Net.Sockets.TcpClient]::new()
    try {
        $task = $client.ConnectAsync("127.0.0.1", $Port)
        if (-not $task.Wait(150)) {
            return $false
        }
        return $client.Connected
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

function Get-LoopbackPortOwnerDetail {
    param([int]$Port)

    try {
        $connection = Get-NetTCPConnection `
            -LocalAddress "127.0.0.1" `
            -LocalPort $Port `
            -State Listen `
            -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $connection) { return "" }
        $process = Get-Process -Id $connection.OwningProcess -ErrorAction SilentlyContinue
        $name = if ($process) { $process.ProcessName } else { "unknown" }
        return "PID $($connection.OwningProcess) ($name)"
    }
    catch {
        return "listener detected; owner unavailable"
    }
}

function Invoke-Cde2Doctor {
    Write-Host "CDE2 Windows + WSL2 doctor"
    Write-Host "Source: $script:Cde2Root"
    Write-Host "Install: $InstallRoot"
    Write-Host "Data: $DataRoot"
    Write-Host "Temp: $TempRoot"
    Write-Host "Ephemeris: $EphemerisRoot"
    $hostIsWindows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
    Add-DoctorCheck "Windows host" $hostIsWindows ([Environment]::OSVersion.VersionString) "Run CDE2 from Windows x64 PowerShell."
    Add-DoctorCheck "64-bit process" ([Environment]::Is64BitProcess) "" "Use 64-bit Windows PowerShell."
    Add-DoctorCheck "local Windows source path" (-not $script:Cde2Root.StartsWith("\\")) $script:Cde2Root "Clone onto a local Windows drive, not a UNC/network path."
    Add-DoctorCheck "ephemeris manifest" (Test-Path -LiteralPath (Join-Path $EphemerisRoot "kernels.manifest.json") -PathType Leaf) $EphemerisRoot "Restore third_party/ephemeris/kernels.manifest.json or select -EphemerisRoot explicitly."
    Add-DoctorCheck "ephemeris cache root" (-not (Test-Cde2WindowsPathContains -Root $script:Cde2Root -Candidate $TempRoot)) $TempRoot "Choose an external -TempRoot; direct maintainer tools use checkout temp/ separately."
    Add-DoctorCheck "public runner" (Test-Path -LiteralPath (Join-Path $script:Cde2Root "tools\wsl\run.ps1")) "" "Restore tracked tools/wsl/run.ps1."
    Add-DoctorCheck "Git for Windows" ($null -ne (Get-Command git.exe -ErrorAction SilentlyContinue)) "" "Install Git for Windows and reopen PowerShell."
    Add-DoctorCheck "WSL" ($null -ne (Get-Command wsl.exe -ErrorAction SilentlyContinue)) "" "Install WSL2 and one glibc x86_64 distribution."
    $doctorDigest = ""
    try {
        $doctorManifest = Assert-OrchestratorBuildCurrent -SkipWslVerification
        $doctorDigest = [string]$doctorManifest.runtimeDigest
        Add-DoctorCheck "current immutable build" $true ([string]$doctorManifest.installation.record)
    }
    catch {
        Add-DoctorCheck "current immutable build" $false $_.Exception.Message "Run .\cde2.ps1 build -Config $Config"
    }

    foreach ($port in @(7777, 7778, 7780, 8787, 8788)) {
        $owner = Get-LoopbackPortOwnerDetail -Port $port
        $occupied = -not [string]::IsNullOrWhiteSpace($owner)
        if (-not $occupied) { $owner = "available" }
        Add-DoctorCheck "loopback port $port" (-not $occupied) $owner ".\cde2.ps1 stop; if still occupied, inspect $owner before retrying"
    }

    try {
        Invoke-WslDev -DevArguments @("doctor", "--profile", "wsl")
    }
    catch {
        Add-DoctorCheck "WSL project doctor" $false $_.Exception.Message "Use the copyable repair commands printed above."
    }
    if ($script:DoctorFailures -ne 0) {
        throw "CDE2 doctor found $script:DoctorFailures failing Windows/WSL checks."
    }
    Write-Host "[doctor] all Windows and WSL checks passed" -ForegroundColor Green
}

function Invoke-Cde2Test {
    # dev.py test performs the WSL manifest/artifact verification in the same
    # prepare/sync pass as the tests. The Windows installation is checked here.
    $buildManifest = Assert-OrchestratorBuildCurrent -SkipWslVerification
    if ($Quick) {
        Invoke-WslDev -DevArguments @("test", "--config", $Config, "--quick")
        return
    }
    $testArguments = @("test", "--config", $Config, "--full")
    if ($OrbitalValidation) {
        $testArguments += @("--orbital-validation", $OrbitalValidation,
            "--validation-budget-minutes", $ValidationBudgetMinutes.ToString([Globalization.CultureInfo]::InvariantCulture),
            "--validation-output-root", $TempRoot, "--validation-data-root", $DataRoot,
            "--validation-ephemeris-root", $EphemerisRoot)
    }
    Invoke-WslDev -DevArguments $testArguments
}
function ConvertTo-Cde2ProcessArgument {
    param([AllowEmptyString()][string]$Value)

    if ($null -eq $Value) { $Value = "" }
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') {
        return $Value
    }
    $builder = [Text.StringBuilder]::new()
    [void]$builder.Append('"')
    $backslashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq '\') {
            $backslashes += 1
            continue
        }
        if ($character -eq '"') {
            [void]$builder.Append(('\' * (($backslashes * 2) + 1)))
            [void]$builder.Append('"')
        }
        else {
            if ($backslashes -gt 0) { [void]$builder.Append(('\' * $backslashes)) }
            [void]$builder.Append($character)
        }
        $backslashes = 0
    }
    if ($backslashes -gt 0) { [void]$builder.Append(('\' * ($backslashes * 2))) }
    [void]$builder.Append('"')
    return $builder.ToString()
}

function Read-Cde2SharedLog {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return "" }
    try {
        $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
        try {
            $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8, $true)
            try { return $reader.ReadToEnd() }
            finally { $reader.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    catch {
        return ""
    }
}

function Invoke-Cde2Start {
    $verificationWatch = [Diagnostics.Stopwatch]::StartNew()
    Write-Host "[start] phase=build-verification state=begin"
    try {
        Assert-OrchestratorBuildCurrent | Out-Null
    }
    catch {
        $verificationWatch.Stop()
        Write-Host "[start] phase=build-verification state=failed elapsed_ms=$([Math]::Round($verificationWatch.Elapsed.TotalMilliseconds))"
        throw
    }
    $verificationWatch.Stop()
    Write-Host "[start] phase=build-verification state=passed elapsed_ms=$([Math]::Round($verificationWatch.Elapsed.TotalMilliseconds))"
    $runtimeRunner = Join-Path $InstallRoot "cde2-runtime.ps1"
    if (-not (Test-Path -LiteralPath $runtimeRunner -PathType Leaf)) {
        throw "Installed runtime launcher is missing. Run: .\cde2.ps1 build -Config $Config"
    }
    $arguments = @("start", "-DataRoot", $DataRoot, "-TempRoot", $TempRoot, "-EphemerisRoot", $EphemerisRoot)
    if ($Distro) { $arguments += @("-Distro", $Distro) }
    if ($WslUser) { $arguments += @("-WslUser", $WslUser) }
    if ($StateRoot) { $arguments += @("-StateRoot", $StateRoot) }
    if ($NoBrowser) { $arguments += "-NoBrowser" }
    Write-Host "[start] phase=service-launch state=begin"
    Invoke-Cde2PowerShellFile -ScriptPath $runtimeRunner -Arguments $arguments
}

function Invoke-Cde2Stop {
    $runtimeRunner = Join-Path $InstallRoot "cde2-runtime.ps1"
    if (-not (Test-Path -LiteralPath $runtimeRunner -PathType Leaf)) {
        Write-Host "[stop] no installed CDE2 runtime exists under $InstallRoot"
        return
    }
    $currentPath = Join-Path $InstallRoot "current.json"
    if (Test-Path -LiteralPath $currentPath -PathType Leaf) {
        $current = Get-Content -LiteralPath $currentPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($current.schema -ne "cde2.current-installation.v1") {
            throw "The selected runtime installation record is invalid: $currentPath"
        }
        if ([string]$current.config -ne $Config) {
            throw "The current installed runtime uses configuration '$($current.config)'. Rerun: .\cde2.ps1 stop -Config $($current.config) -InstallRoot `"$InstallRoot`""
        }
    }
    $arguments = @("stop", "-DataRoot", $DataRoot, "-TempRoot", $TempRoot, "-EphemerisRoot", $EphemerisRoot)
    if ($Distro) { $arguments += @("-Distro", $Distro) }
    if ($WslUser) { $arguments += @("-WslUser", $WslUser) }
    if ($StateRoot) { $arguments += @("-StateRoot", $StateRoot) }
    Invoke-Cde2PowerShellFile -ScriptPath $runtimeRunner -Arguments $arguments
}

function Assert-PackageGitState {
    if (-not (Test-Path -LiteralPath (Join-Path $script:Cde2Root ".git"))) {
        throw "An unpacked source release cannot create another package; package from a clean Git tag."
    }
    $status = @(& git.exe -C $script:Cde2Root status --porcelain=v1 --untracked-files=normal)
    if ($LASTEXITCODE -ne 0 -or $status.Count -ne 0) {
        throw "package requires a clean worktree, including no untracked files."
    }
    $tags = @(& git.exe -C $script:Cde2Root tag --points-at HEAD | Where-Object { $_ })
    if ($LASTEXITCODE -ne 0 -or $tags.Count -ne 1 -or $tags[0] -notmatch '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
        throw "package requires HEAD to have exactly one vMAJOR.MINOR.PATCH tag."
    }
    return [string]$tags[0]
}

function Convert-WslPathToWindows {
    param([Parameter(Mandatory = $true)][string]$LinuxPath)

    $arguments = @()
    if (-not [string]::IsNullOrWhiteSpace($Distro)) {
        $arguments += @("-d", $Distro)
    }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) {
        $arguments += @("-u", $WslUser)
    }
    $arguments += @("--", "wslpath", "-w", $LinuxPath)
    $converted = @(& wsl.exe @arguments)
    if ($LASTEXITCODE -ne 0 -or $converted.Count -eq 0) {
        throw "Could not convert WSL artifact path to Windows: $LinuxPath"
    }
    return [string]$converted[-1].Trim()
}

function Convert-WindowsPathToWsl {
    param([Parameter(Mandatory = $true)][string]$WindowsPath)

    $resolved = (Resolve-Path -LiteralPath $WindowsPath -ErrorAction Stop).ProviderPath
    if ($resolved -notmatch '^[A-Za-z]:\\') {
        throw "Only a local Windows drive path can be translated for WSL: $resolved"
    }
    $arguments = @()
    if (-not [string]::IsNullOrWhiteSpace($Distro)) {
        $arguments += @("-d", $Distro)
    }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) {
        $arguments += @("-u", $WslUser)
    }
    $arguments += @("--", "wslpath", "-a", "-u", $resolved.Replace('\', '/'))
    $converted = @(& wsl.exe @arguments | ForEach-Object { ([string]$_).Trim() } | Where-Object { $_ })
    if ($LASTEXITCODE -ne 0 -or $converted.Count -ne 1 -or -not $converted[0].StartsWith('/')) {
        throw "Could not convert Windows path to WSL for the selected distribution: $resolved"
    }
    return [string]$converted[0]
}

function Invoke-Cde2ReleaseEnvironmentHelper {
    param(
        [Parameter(Mandatory = $true)][string]$WorkspaceRoot,
        [Parameter(Mandatory = $true)][ValidateSet("create", "cleanup")][string]$HelperAction,
        [Parameter(Mandatory = $true)][string]$Target
    )

    $wsl = Get-Command wsl.exe -ErrorAction Stop
    $linuxWorkspace = Convert-WindowsPathToWsl -WindowsPath $WorkspaceRoot
    $arguments = @()
    if ($Distro) { $arguments += @("-d", $Distro) }
    if ($WslUser) { $arguments += @("-u", $WslUser) }
    $arguments += @(
        "--cd", $linuxWorkspace,
        "--", "bash", "$linuxWorkspace/tools/release/env.sh", $HelperAction, $Target
    )
    if ($HelperAction -eq "create") {
        $arguments += [string]$env:CDE2_WSL_CONDA_BASE
    }
    & $wsl.Source @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "WSL release environment helper '$HelperAction' failed with exit code $LASTEXITCODE."
    }
}

function Invoke-ExtractedReleaseVerification {
    param(
        [Parameter(Mandatory = $true)][string]$ArchivePath,
        [Parameter(Mandatory = $true)][string]$Tag
    )

    $verificationParent = Join-Path ([IO.Path]::GetTempPath()) ("CDE2 release verification " + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $verificationParent | Out-Null
    $startProcess = $null
    $releaseRunner = ""
    $common = @()
    $freshState = "/tmp/cde2-release-verify-$([Guid]::NewGuid().ToString('N'))"
    $freshCondaPrefix = "$freshState/envs/cde2-wsl"
    $freshWslInstallRoot = "$freshState/installations"
    $verificationInstallRoot = Join-Path $verificationParent "CDE2 Runtime"
    $verificationDataRoot = Join-Path $verificationInstallRoot "data"
    $verificationTempRoot = Join-Path $verificationInstallRoot "temp"
    $previousLocalAppData = [string]$env:LOCALAPPDATA
    $previousWslCondaPrefix = [string]$env:CDE2_WSL_CONDA_PREFIX
    $previousWslInstallRoot = [string]$env:CDE2_WSL_INSTALL_ROOT
    $verificationFailure = $null
    try {
        Expand-Archive -LiteralPath $ArchivePath -DestinationPath $verificationParent -Force
        $releaseRoot = Join-Path $verificationParent "cde2_web-$Tag"
        $releaseRunner = Join-Path $releaseRoot "cde2.ps1"
        if (-not (Test-Path -LiteralPath $releaseRunner -PathType Leaf)) {
            throw "Unpacked release lacks cde2.ps1: $releaseRoot"
        }
        $verificationEphemerisRoot = Join-Path $releaseRoot "third_party\ephemeris"
        $common = @(
            "-StateRoot", $freshState,
            "-InstallRoot", $verificationInstallRoot,
            "-DataRoot", $verificationDataRoot,
            "-TempRoot", $verificationTempRoot,
            "-EphemerisRoot", $verificationEphemerisRoot,
            "-Config", "Release"
        )
        if ($Distro) { $common += @("-Distro", $Distro) }
        if ($WslUser) { $common += @("-WslUser", $WslUser) }

        # Re-run the manual installation contract against disposable prefixes.
        # The exact lock files remain the authority; no top-level setup/install
        # command is introduced for ordinary collaborators.
        Invoke-Cde2ReleaseEnvironmentHelper `
            -WorkspaceRoot $releaseRoot `
            -HelperAction "create" `
            -Target $freshCondaPrefix
        $env:CDE2_WSL_CONDA_PREFIX = $freshCondaPrefix
        $env:CDE2_WSL_INSTALL_ROOT = $freshWslInstallRoot
        $bootstrapRunner = Join-Path $releaseRoot "tools\wsl\run.ps1"
        $bootstrapCommon = @(
            "-WorkspaceRoot", $releaseRoot,
            "-StateRoot", $freshState,
            "-InstallRoot", $freshWslInstallRoot,
            "-CondaPrefix", $freshCondaPrefix,
            "-Config", "Release"
        )
        if ($Distro) { $bootstrapCommon += @("-Distro", $Distro) }
        if ($WslUser) { $bootstrapCommon += @("-WslUser", $WslUser) }
        Invoke-Cde2PowerShellFile `
            -ScriptPath $bootstrapRunner `
            -Arguments ($bootstrapCommon + @("-DevArguments", "bootstrap-python"))
        Invoke-Cde2PowerShellFile `
            -ScriptPath $bootstrapRunner `
            -Arguments ($bootstrapCommon + @("-DevArguments", "bootstrap-frontend"))
        Invoke-Cde2PowerShellFile `
            -ScriptPath $bootstrapRunner `
            -Arguments ($bootstrapCommon + @("-DevArguments", "bootstrap-validation"))

        $temporaryLocalAppData = Join-Path $verificationParent "Local App Data"
        New-Item -ItemType Directory -Force -Path $temporaryLocalAppData | Out-Null
        $env:LOCALAPPDATA = $temporaryLocalAppData

        Invoke-Cde2PowerShellFile -ScriptPath $releaseRunner -Arguments (@("version") + $common)
        Invoke-Cde2PowerShellFile `
            -ScriptPath $releaseRunner `
            -Arguments (@("build") + $common)
        Invoke-Cde2PowerShellFile -ScriptPath $releaseRunner -Arguments (@("doctor") + $common)
        Invoke-Cde2PowerShellFile -ScriptPath $releaseRunner -Arguments (@("test") + $common)
        $startStdout = Join-Path $verificationParent "start-smoke.stdout.log"
        $startStderr = Join-Path $verificationParent "start-smoke.stderr.log"
        $startArguments = @(Get-ChildPowerShellArguments -ScriptPath $releaseRunner) + @("start", "-NoBrowser") + $common
        $startCommandLine = ($startArguments | ForEach-Object { ConvertTo-Cde2ProcessArgument -Value ([string]$_) }) -join ' '
        $startProcess = Start-Process `
            -FilePath $script:PowerShellExe `
            -ArgumentList $startCommandLine `
            -RedirectStandardOutput $startStdout `
            -RedirectStandardError $startStderr `
            -WindowStyle Hidden `
            -PassThru
        $deadline = [DateTime]::UtcNow.AddMinutes(3)
        $startReady = $false
        while (-not $startProcess.HasExited -and [DateTime]::UtcNow -lt $deadline) {
            $startOutput = Read-Cde2SharedLog -Path $startStdout
            if (
                $startOutput.Contains("[start] Dashboard: http://127.0.0.1:8788") `
                -and (Test-LocalTcpPort -Port 8787) `
                -and (Test-LocalTcpPort -Port 8788)
            ) {
                $startReady = $true
                break
            }
            Start-Sleep -Milliseconds 250
        }
        if (-not $startReady) {
            $startError = (Read-Cde2SharedLog -Path $startStderr).Trim()
            throw "Unpacked release start smoke did not become ready: $startError"
        }
        Invoke-Cde2PowerShellFile -ScriptPath $releaseRunner -Arguments (@("stop") + $common)
        try { Wait-Process -Id $startProcess.Id -Timeout 30 -ErrorAction Stop }
        catch { throw "Unpacked release foreground start did not exit after verified stop." }
        $startProcess.Refresh()
        if ($startProcess.ExitCode -ne 0) {
            throw "Unpacked release foreground start exited with code $($startProcess.ExitCode)."
        }
        Write-Host "[package] unpacked source passed fresh-state doctor/build/full-test/start/stop verification"
    }
    catch {
        $verificationFailure = $_
    }
    finally {
        if ($startProcess -and -not $startProcess.HasExited) {
            if ($releaseRunner -and (Test-Path -LiteralPath $releaseRunner -PathType Leaf)) {
                try { Invoke-Cde2PowerShellFile -ScriptPath $releaseRunner -Arguments (@("stop") + $common) }
                catch { Write-Warning "Unpacked release cleanup stop failed: $_" }
            }
            try { Wait-Process -Id $startProcess.Id -Timeout 20 -ErrorAction Stop }
            catch {
                $startProcess.Refresh()
                if (-not $startProcess.HasExited) {
                    Stop-Process -Id $startProcess.Id -Force -ErrorAction SilentlyContinue
                }
            }
        }
        if ([string]::IsNullOrEmpty($previousLocalAppData)) {
            Remove-Item Env:LOCALAPPDATA -ErrorAction SilentlyContinue
        }
        else {
            $env:LOCALAPPDATA = $previousLocalAppData
        }
        if ([string]::IsNullOrEmpty($previousWslCondaPrefix)) {
            Remove-Item Env:CDE2_WSL_CONDA_PREFIX -ErrorAction SilentlyContinue
        }
        else {
            $env:CDE2_WSL_CONDA_PREFIX = $previousWslCondaPrefix
        }
        if ([string]::IsNullOrEmpty($previousWslInstallRoot)) {
            Remove-Item Env:CDE2_WSL_INSTALL_ROOT -ErrorAction SilentlyContinue
        }
        else {
            $env:CDE2_WSL_INSTALL_ROOT = $previousWslInstallRoot
        }
        try {
            Invoke-Cde2ReleaseEnvironmentHelper `
                -WorkspaceRoot $script:Cde2Root `
                -HelperAction "cleanup" `
                -Target $freshState
        }
        catch {
            Write-Warning "Fresh WSL release verification state cleanup failed: $_"
        }
        if (Test-Path -LiteralPath $verificationParent) {
            try { Remove-Item -LiteralPath $verificationParent -Recurse -Force }
            catch { Write-Warning "Release verification directory cleanup failed: $_" }
        }
    }
    if ($verificationFailure) {
        throw $verificationFailure
    }
}

function Publish-Cde2StagedRelease {
    param(
        [Parameter(Mandatory = $true)][string]$StageRoot,
        [Parameter(Mandatory = $true)][string]$DestinationRoot,
        [Parameter(Mandatory = $true)][string]$Tag
    )

    $names = @(
        "CDE2-Source-$Tag.zip",
        "CDE2-Source-$Tag.manifest.json",
        "CDE2-Source-$Tag.sha256"
    )
    New-Item -ItemType Directory -Force -Path $DestinationRoot | Out-Null
    $promotionId = [Guid]::NewGuid().ToString("N")
    $records = New-Object System.Collections.Generic.List[object]
    try {
        foreach ($name in $names) {
            $source = Join-Path $StageRoot $name
            if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
                throw "Verified release staging is missing $name"
            }
            $destination = Join-Path $DestinationRoot $name
            $temporary = Join-Path $DestinationRoot ".$name.$promotionId.tmp"
            $backup = Join-Path $DestinationRoot ".$name.$promotionId.backup"
            Copy-Item -LiteralPath $source -Destination $temporary
            if ((Get-FileHash $source -Algorithm SHA256).Hash -ne (Get-FileHash $temporary -Algorithm SHA256).Hash) {
                throw "Release promotion copy verification failed for $name"
            }
            $records.Add([pscustomobject]@{
                destination = $destination
                temporary = $temporary
                backup = $backup
                hadDestination = (Test-Path -LiteralPath $destination -PathType Leaf)
                promoted = $false
            })
        }
        foreach ($record in $records) {
            if ($record.hadDestination) {
                [IO.File]::Replace($record.temporary, $record.destination, $record.backup, $true)
            }
            else {
                [IO.File]::Move($record.temporary, $record.destination)
            }
            $record.promoted = $true
        }
    }
    catch {
        for ($index = $records.Count - 1; $index -ge 0; $index--) {
            $record = $records[$index]
            if ($record.promoted) {
                if ($record.hadDestination -and (Test-Path -LiteralPath $record.backup -PathType Leaf)) {
                    if (Test-Path -LiteralPath $record.destination -PathType Leaf) {
                        Move-Cde2FileAtomic `
                            -TemporaryPath $record.backup `
                            -DestinationPath $record.destination
                    }
                    else {
                        [IO.File]::Move($record.backup, $record.destination)
                    }
                }
                elseif (-not $record.hadDestination) {
                    Remove-Item -LiteralPath $record.destination -Force -ErrorAction SilentlyContinue
                }
            }
        }
        throw
    }
    finally {
        foreach ($record in $records) {
            Remove-Item -LiteralPath $record.temporary, $record.backup -Force -ErrorAction SilentlyContinue
        }
    }
}

function Invoke-Cde2Package {
    $tag = Assert-PackageGitState
    $digest = Get-Cde2SourceDigest
    $stageRoot = Join-Path $script:LocalCde2Root ("package-stage\" + [Guid]::NewGuid().ToString("N"))
    try {
        Invoke-Cde2Build
        Invoke-Cde2Test
        if ((Get-Cde2SourceDigest) -ne $digest) {
            throw "Source changed during the release gate. Rerun package from a clean tag."
        }

        New-Item -ItemType Directory -Force -Path $stageRoot | Out-Null
        $sourceTar = Join-Path $stageRoot "source.tar"
        & git.exe -C $script:Cde2Root archive --format=tar --output=$sourceTar HEAD
        if ($LASTEXITCODE -ne 0) { throw "Windows git archive failed." }
        $sourceTarHash = (Get-FileHash -LiteralPath $sourceTar -Algorithm SHA256).Hash.ToLowerInvariant()
        Invoke-WslDev -DevArguments @(
            "package-source", "--version", $tag,
            "--package-root", (Convert-WindowsPathToWsl -WindowsPath $stageRoot),
            "--source-tar", (Convert-WindowsPathToWsl -WindowsPath $sourceTar),
            "--source-tar-sha256", $sourceTarHash
        )
        Remove-Item -LiteralPath $sourceTar
        $archive = Join-Path $stageRoot "CDE2-Source-$tag.zip"
        Invoke-ExtractedReleaseVerification -ArchivePath $archive -Tag $tag
        $packageRoot = Join-Path $InstallRoot "packages"
        Publish-Cde2StagedRelease -StageRoot $stageRoot -DestinationRoot $packageRoot -Tag $tag
        Write-Host "[package] release artifacts are under $packageRoot"
    }
    finally {
        if (Test-Path -LiteralPath $stageRoot -PathType Container) {
            try { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
            catch { Write-Warning "Release staging cleanup failed: $_" }
        }
    }
}

function Get-GitlessReleaseContentDigest {
    param([Parameter(Mandatory = $true)]$ReleaseManifest)

    $names = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
    foreach ($entry in @($ReleaseManifest.files)) {
        if ($null -eq $entry.path -or [string]::IsNullOrWhiteSpace([string]$entry.path)) {
            throw "CDE2_RELEASE.json contains an invalid file entry."
        }
        [void]$names.Add(([string]$entry.path).Replace('\', '/'))
    }
    $excludedRoots = @(".git", ".codex", ".vscode", ".vs", ".venv", ".conda", "data", "static", "temp", "dist", "node_modules", "out", "build")
    Get-ChildItem -LiteralPath $script:Cde2Root -File -Recurse -Force | ForEach-Object {
        $relative = $_.FullName.Substring($script:Cde2Root.Length).TrimStart('\', '/').Replace('\', '/')
        $first = ($relative -split '/', 2)[0]
        $isEphemerisKernel = $relative.StartsWith("third_party/ephemeris/kernels/", [StringComparison]::Ordinal)
        if ($relative -ne "CDE2_RELEASE.json" -and $first -notin $excludedRoots -and -not $isEphemerisKernel) {
            [void]$names.Add($relative)
        }
    }
    $ordered = New-Object 'System.Collections.Generic.List[string]'
    foreach ($name in $names) { $ordered.Add($name) }
    $ordered.Sort([StringComparer]::Ordinal)

    $hasher = [Security.Cryptography.SHA256]::Create()
    try {
        $nul = [byte[]]@(0)
        foreach ($name in $ordered) {
            $path = Join-Path $script:Cde2Root ($name.Replace('/', '\'))
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                $fileHash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
            }
            else {
                $missingBytes = [Text.Encoding]::UTF8.GetBytes("<missing>")
                $missingHasher = [Security.Cryptography.SHA256]::Create()
                try { $fileHash = ([BitConverter]::ToString($missingHasher.ComputeHash($missingBytes))).Replace("-", "").ToLowerInvariant() }
                finally { $missingHasher.Dispose() }
            }
            $pathBytes = [Text.Encoding]::UTF8.GetBytes($name)
            $hashBytes = [Text.Encoding]::ASCII.GetBytes($fileHash)
            [void]$hasher.TransformBlock($pathBytes, 0, $pathBytes.Length, $pathBytes, 0)
            [void]$hasher.TransformBlock($nul, 0, 1, $nul, 0)
            [void]$hasher.TransformBlock($hashBytes, 0, $hashBytes.Length, $hashBytes, 0)
            [void]$hasher.TransformBlock($nul, 0, 1, $nul, 0)
        }
        [void]$hasher.TransformFinalBlock([byte[]]@(), 0, 0)
        return ([BitConverter]::ToString($hasher.Hash)).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $hasher.Dispose()
    }
}

function Write-Cde2InstalledVersion {
    $currentPath = Join-Path $InstallRoot "current.json"
    if (-not (Test-Path -LiteralPath $currentPath -PathType Leaf)) {
        Write-Host "CDE2 installed runtime"
        Write-Host "  state:   not installed"
        Write-Host "  root:    $InstallRoot"
        return
    }
    try {
        $current = Get-Content -LiteralPath $currentPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $recordPath = Join-Path $InstallRoot ([string]$current.installationRecord).Replace('/', '\')
        $record = Get-Content -LiteralPath $recordPath -Raw -Encoding UTF8 | ConvertFrom-Json
        Write-Host "CDE2 installed runtime"
        Write-Host "  runtime: $($record.runtimeDigest)"
        Write-Host "  source:  $($record.sourceDigest)"
        Write-Host "  config:  $($record.config)"
        Write-Host "  root:    $InstallRoot"
        Write-Host "  data:    $($record.dataRoot)"
        Write-Host "  temp:    $($record.tempRoot)"
        Write-Host "  ephemeris: $($record.ephemerisRoot)"
    }
    catch {
        Write-Host "CDE2 installed runtime"
        Write-Host "  state:   invalid ($($_.Exception.Message))"
        Write-Host "  root:    $InstallRoot"
    }
}

function Invoke-Cde2Version {
    $gitDirectory = Join-Path $script:Cde2Root ".git"
    if (Test-Path -LiteralPath $gitDirectory) {
        $commit = (& git.exe -C $script:Cde2Root rev-parse HEAD).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Could not read Git commit." }
        $status = @(& git.exe -C $script:Cde2Root status --porcelain=v1 --untracked-files=normal)
        $tags = @(& git.exe -C $script:Cde2Root tag --points-at HEAD | Where-Object { $_ })
        $state = if ($status.Count -eq 0) { "clean" } else { "dirty" }
        $tagText = if ($tags.Count -eq 0) { "untagged" } else { $tags -join "," }
        Write-Host "CDE2 Git checkout"
        Write-Host "  tag:    $tagText"
        Write-Host "  commit: $commit"
        Write-Host "  state:  $state"
        Write-Cde2InstalledVersion
        return
    }

    $releasePath = Join-Path $script:Cde2Root "CDE2_RELEASE.json"
    if (-not (Test-Path -LiteralPath $releasePath -PathType Leaf)) {
        throw "This directory is neither a Git checkout nor a CDE2 source release."
    }
    $release = Get-Content -LiteralPath $releasePath -Raw -Encoding UTF8 | ConvertFrom-Json
    $contentDigest = Get-GitlessReleaseContentDigest -ReleaseManifest $release
    $state = if ($contentDigest -eq [string]$release.contentDigest) { "pristine" } else { "modified" }
    Write-Host "CDE2 source release"
    Write-Host "  version: v$($release.version)"
    Write-Host "  commit:  $($release.commit)"
    Write-Host "  state:   $state"
    Write-Host "  content: $contentDigest"
    Write-Cde2InstalledVersion
}

switch ($Action) {
    "doctor" { Invoke-Cde2Doctor }
    "build" { Invoke-Cde2Build }
    "test" { Invoke-Cde2Test }
    "start" { Invoke-Cde2Start }
    "stop" { Invoke-Cde2Stop }
    "package" { Invoke-Cde2Package }
    "version" { Invoke-Cde2Version }
}
