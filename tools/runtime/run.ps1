[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("doctor", "start", "stop", "version")]
    [string]$Action,

    [Parameter(Mandatory = $true)]
    [string]$InstallRoot,

    [Parameter(Mandatory = $true)]
    [string]$InstallationRecord,

    [string]$Distro = "",
    [string]$WslUser = "",
    [string]$DataRoot = "",
    [string]$TempRoot = "",
    [string]$EphemerisRoot = "",
    [string]$StateRoot = "",
    [switch]$NoBrowser
)

Set-StrictMode -Version 3.0
$ErrorActionPreference = "Stop"

function Assert-Cde2InstallationChecksums {
    param([Parameter(Mandatory = $true)][string]$RecordPath)

    $root = (Resolve-Path -LiteralPath (Split-Path -Parent $RecordPath) -ErrorAction Stop).ProviderPath.TrimEnd('\')
    $manifestPath = Join-Path $root "SHA256SUMS"
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "The installed runtime checksum manifest is missing: $manifestPath"
    }
    $expected = @{}
    foreach ($line in [IO.File]::ReadAllLines($manifestPath, [Text.Encoding]::UTF8)) {
        if ($line -notmatch '^([0-9a-fA-F]{64})  (.+)$') {
            throw "The installed runtime checksum manifest is invalid: $manifestPath"
        }
        $relative = $Matches[2].Replace('/', '\')
        if (
            [IO.Path]::IsPathRooted($relative) `
            -or @($relative -split '[\\/]' | Where-Object { $_ -eq ".." }).Count -ne 0
        ) {
            throw "The installed runtime checksum manifest contains an unsafe path: $relative"
        }
        $candidate = [IO.Path]::GetFullPath((Join-Path $root $relative))
        $prefix = $root + [IO.Path]::DirectorySeparatorChar
        if (-not $candidate.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "The installed runtime checksum path escapes the installation: $relative"
        }
        $item = Get-Item -LiteralPath $candidate -Force -ErrorAction Stop
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "The installed runtime checksum target is unsafe: $candidate"
        }
        $key = $candidate.Substring($root.Length).TrimStart('\').Replace('\', '/')
        if ($expected.ContainsKey($key)) { throw "Duplicate installed runtime checksum path: $key" }
        $expected[$key] = $Matches[1].ToLowerInvariant()
    }
    $actual = @(Get-ChildItem -LiteralPath $root -File -Recurse -Force | Where-Object { $_.FullName -ne $manifestPath })
    if ($actual.Count -ne $expected.Count) { throw "The installed runtime has unmanifested or missing files: $root" }
    foreach ($item in $actual) {
        $key = $item.FullName.Substring($root.Length).TrimStart('\').Replace('\', '/')
        if (-not $expected.ContainsKey($key)) { throw "The installed runtime has an unmanifested file: $key" }
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "The installed runtime contains an unsafe reparse-point file: $key"
        }
        $actualHash = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne [string]$expected[$key]) { throw "Installed runtime checksum mismatch: $key" }
    }
}

Assert-Cde2InstallationChecksums -RecordPath $InstallationRecord

$record = Get-Content -LiteralPath $InstallationRecord -Raw -Encoding UTF8 | ConvertFrom-Json
if ($record.schema -ne "cde2.windows-installation.v1") {
    throw "Unsupported CDE2 installation record: $InstallationRecord"
}
$runtimeDigest = [string]$record.runtimeDigest
if ($runtimeDigest -notmatch '^[0-9a-f]{64}$') {
    throw "The CDE2 installation record has an invalid runtime digest."
}
$configuration = [string]$record.config
if ($configuration -notin @("Debug", "Release", "Distribution")) {
    throw "The CDE2 installation record has an invalid build configuration."
}
if ([string]::IsNullOrWhiteSpace($Distro)) { $Distro = [string]$record.wsl.distro }
if ([string]::IsNullOrWhiteSpace($WslUser)) { $WslUser = [string]$record.wsl.user }
if ([string]::IsNullOrWhiteSpace($DataRoot)) { $DataRoot = [string]$record.dataRoot }
if ([string]::IsNullOrWhiteSpace($DataRoot)) { $DataRoot = Join-Path $InstallRoot "data" }
if ([string]::IsNullOrWhiteSpace($TempRoot)) { $TempRoot = [string]$record.tempRoot }
if ([string]::IsNullOrWhiteSpace($TempRoot)) { $TempRoot = Join-Path $InstallRoot "temp" }
if ([string]::IsNullOrWhiteSpace($EphemerisRoot)) { $EphemerisRoot = [string]$record.ephemerisRoot }
if ([string]::IsNullOrWhiteSpace($EphemerisRoot)) {
    throw "The installed runtime has no ephemeris root binding. Rebuild it from the source checkout."
}
foreach ($rootSpec in @(
    @{ Name="DataRoot"; Value=$DataRoot },
    @{ Name="TempRoot"; Value=$TempRoot },
    @{ Name="EphemerisRoot"; Value=$EphemerisRoot }
)) {
    if (-not [IO.Path]::IsPathRooted([string]$rootSpec.Value)) {
        throw "CDE2 $($rootSpec.Name) must be an absolute Windows path: $($rootSpec.Value)"
    }
}
$DataRoot = [IO.Path]::GetFullPath($DataRoot)
$TempRoot = [IO.Path]::GetFullPath($TempRoot)
$EphemerisRoot = [IO.Path]::GetFullPath($EphemerisRoot)
$payloadRoot = [string]$record.wsl.payloadRoot
if ([string]::IsNullOrWhiteSpace($StateRoot)) { $StateRoot = [string]$record.wsl.stateRoot }
if (-not $StateRoot.StartsWith('/') -or $StateRoot.StartsWith('/mnt/', [StringComparison]::Ordinal)) {
    throw "CDE2 StateRoot must be an absolute WSL-native path outside /mnt: $StateRoot"
}
$condaBase = [string]$record.wsl.condaBase
$condaPrefix = [string]$record.wsl.condaPrefix
$runtimeScript = "$payloadRoot/tools/runtime.sh"
$workerDigest = [string]$record.gmat.workerDigest
if ([string]::IsNullOrWhiteSpace($workerDigest)) { $workerDigest = $runtimeDigest }

function ConvertTo-Cde2NativeArgument {
    param([AllowEmptyString()][string]$Value)

    if ($null -eq $Value) { $Value = "" }
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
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

function ConvertTo-Cde2EncodedArgument {
    param([AllowEmptyString()][string]$Value)
    if ($null -eq $Value) { $Value = "" }
    return "b$([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value)))"
}

function Get-Cde2WslPrefix {
    $arguments = @()
    if (-not [string]::IsNullOrWhiteSpace($Distro)) { $arguments += @("-d", $Distro) }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) { $arguments += @("-u", $WslUser) }
    return $arguments
}

function ConvertTo-Cde2WslPath {
    param(
        [Parameter(Mandatory = $true)][string]$WindowsPath,
        [Parameter(Mandatory = $true)][string]$Subject
    )

    $inputPath = ([IO.Path]::GetFullPath($WindowsPath)).Replace('\', '/')
    $arguments = @(Get-Cde2WslPrefix) + @("--", "wslpath", "-a", "-u", $inputPath)
    $output = @(& wsl.exe @arguments)
    if ($LASTEXITCODE -ne 0 -or $output.Count -ne 1) {
        throw "The selected WSL instance could not translate $Subject '$WindowsPath'."
    }
    $result = ([string]$output[0]).Trim()
    if (-not $result.StartsWith('/')) { throw "WSL returned an invalid $Subject path: $result" }
    return $result
}

function Get-Cde2RuntimeArguments {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("start", "stop", "doctor")][string]$RuntimeAction,
        [string]$RunId = ""
    )

    $dataRootWsl = ConvertTo-Cde2WslPath -WindowsPath $DataRoot -Subject "DataRoot"
    $tempRootWsl = ConvertTo-Cde2WslPath -WindowsPath $TempRoot -Subject "TempRoot"
    $ephemerisRootWsl = ConvertTo-Cde2WslPath -WindowsPath $EphemerisRoot -Subject "EphemerisRoot"
    return @(Get-Cde2WslPrefix) + @(
        "--", "bash", $runtimeScript,
        (ConvertTo-Cde2EncodedArgument $RuntimeAction),
        (ConvertTo-Cde2EncodedArgument $configuration),
        (ConvertTo-Cde2EncodedArgument $dataRootWsl),
        (ConvertTo-Cde2EncodedArgument $tempRootWsl),
        (ConvertTo-Cde2EncodedArgument $ephemerisRootWsl),
        (ConvertTo-Cde2EncodedArgument $stateRoot),
        (ConvertTo-Cde2EncodedArgument $condaBase),
        (ConvertTo-Cde2EncodedArgument $condaPrefix),
        (ConvertTo-Cde2EncodedArgument $RunId),
        (ConvertTo-Cde2EncodedArgument $runtimeDigest)
    )
}

function Invoke-Cde2RuntimeWsl {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("start", "stop", "doctor")][string]$RuntimeAction,
        [string]$RunId = ""
    )

    $arguments = Get-Cde2RuntimeArguments -RuntimeAction $RuntimeAction -RunId $RunId
    & wsl.exe @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "CDE2 WSL runtime '$RuntimeAction' failed with exit code $LASTEXITCODE."
    }
}

function Get-Cde2WorkerArguments {
    param(
        [Parameter(Mandatory = $true)][string]$WorkerAction,
        [string]$ResultFile = ""
    )

    $workerWorkspace = Join-Path $PSScriptRoot "workspace"
    $workerDriver = Join-Path $workerWorkspace "tools\gmat\gmat_worker.ps1"
    if (-not (Test-Path -LiteralPath $workerDriver -PathType Leaf)) {
        throw "The installed GMAT worker driver is missing: $workerDriver"
    }
    $arguments = @(
        "-NoLogo", "-NoProfile"
    )
    $powerShellExe = (Get-Process -Id $PID -ErrorAction Stop).Path
    if ($powerShellExe.EndsWith("powershell.exe", [StringComparison]::OrdinalIgnoreCase)) {
        $arguments += @("-ExecutionPolicy", "Bypass")
    }
    $arguments += @(
        "-File", $workerDriver,
        "-Action", $WorkerAction,
        "-WorkspaceRoot", $workerWorkspace,
        "-SourceDigest", $workerDigest
    )
    if (-not [string]::IsNullOrWhiteSpace($Distro)) { $arguments += @("-Distro", $Distro) }
    if (-not [string]::IsNullOrWhiteSpace($WslUser)) { $arguments += @("-WslUser", $WslUser) }
    if (-not [string]::IsNullOrWhiteSpace($ResultFile)) { $arguments += @("-ResultFile", $ResultFile) }
    return [pscustomobject]@{ Executable = $powerShellExe; Arguments = $arguments }
}

function Invoke-Cde2Worker {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("doctor", "start", "stop")][string]$WorkerAction,
        [switch]$Capture
    )

    if ($Capture) {
        # The GMAT bridge can inherit its launcher's stdout/stderr handles.
        # Do not attach managed capture pipes or Start-Process redirection to
        # that process tree.  The worker writes its bounded, non-secret lease
        # to a private result file while this launcher waits only for the
        # direct worker process.
        $captureRoot = Join-Path $env:LOCALAPPDATA "CDE2\temp\process-capture"
        New-Item -ItemType Directory -Force -Path $captureRoot | Out-Null
        $captureId = [Guid]::NewGuid().ToString("N")
        $resultPath = Join-Path $captureRoot "$captureId.worker-result.json"
        $command = Get-Cde2WorkerArguments -WorkerAction $WorkerAction -ResultFile $resultPath
        $process = $null
        try {
            $commandLine = @($command.Arguments | ForEach-Object {
                ConvertTo-Cde2NativeArgument -Value ([string]$_)
            }) -join ' '
            $process = Start-Process `
                -FilePath $command.Executable `
                -ArgumentList $commandLine `
                -WindowStyle Hidden `
                -PassThru
            $process.WaitForExit()
            $process.Refresh()
            if (-not $process.HasExited) {
                throw "GMAT worker '$WorkerAction' direct process did not exit after WaitForExit."
            }
            $exitCode = [int]$process.ExitCode
            if ($exitCode -ne 0) { throw "GMAT worker '$WorkerAction' failed with exit code $exitCode." }
            if (-not (Test-Path -LiteralPath $resultPath -PathType Leaf)) {
                throw "GMAT worker '$WorkerAction' did not write its result file."
            }
            $output = New-Object System.Collections.Generic.List[string]
            Get-Content -LiteralPath $resultPath -Encoding UTF8 | ForEach-Object {
                $line = [string]$_
                $output.Add($line)
                Write-Host $line
            }
            return @($output)
        }
        finally {
            if ($process) { $process.Dispose() }
            Remove-Item -LiteralPath $resultPath -Force -ErrorAction SilentlyContinue
        }
    }
    $command = Get-Cde2WorkerArguments -WorkerAction $WorkerAction
    & $command.Executable @($command.Arguments)
    if ($LASTEXITCODE -ne 0) { throw "GMAT worker '$WorkerAction' failed with exit code $LASTEXITCODE." }
}

function Get-Cde2WorkerLease {
    $output = @(Invoke-Cde2Worker -WorkerAction "start" -Capture)
    for ($index = $output.Count - 1; $index -ge 0; $index--) {
        $line = ([string]$output[$index]).Trim()
        if (-not $line.StartsWith('{')) { continue }
        try { $candidate = $line | ConvertFrom-Json } catch { continue }
        if ($candidate.action -eq "start" -and $candidate.ok -eq $true) { return $candidate }
    }
    throw "The installed GMAT worker did not return a valid start lease."
}

function Read-Cde2Log {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return "" }
    try {
        $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
        try {
            $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8, $true)
            try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    catch { return "" }
}

function Test-Cde2Port {
    param([Parameter(Mandatory = $true)][int]$Port)
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $task = $client.ConnectAsync("127.0.0.1", $Port)
        return $task.Wait(150) -and $client.Connected
    }
    catch { return $false }
    finally { $client.Dispose() }
}

function Invoke-Cde2InstalledDoctor {
    Write-Host "CDE2 installed runtime doctor"
    Write-Host "  installation: $InstallationRecord"
    Write-Host "  runtime:      $runtimeDigest"
    Write-Host "  configuration: $configuration"
    Write-Host "  payload:      $payloadRoot"
    Write-Host "  data:         $DataRoot"
    Write-Host "  temp:         $TempRoot"
    Write-Host "  ephemeris:    $EphemerisRoot"
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) { throw "WSL is unavailable." }
    New-Item -ItemType Directory -Force -Path $DataRoot, $TempRoot, $EphemerisRoot, (Join-Path $EphemerisRoot "kernels") | Out-Null
    Invoke-Cde2RuntimeWsl -RuntimeAction "doctor"
    Invoke-Cde2Worker -WorkerAction "doctor"
    Write-Host "[doctor] installed runtime is ready" -ForegroundColor Green
}

function Invoke-Cde2InstalledStart {
    New-Item -ItemType Directory -Force -Path $DataRoot, $TempRoot, $EphemerisRoot, (Join-Path $EphemerisRoot "kernels") | Out-Null
    $lease = $null
    $process = $null
    $runId = [Guid]::NewGuid().ToString("N")
    $logRoot = Join-Path $env:LOCALAPPDATA "CDE2\logs\runtime"
    New-Item -ItemType Directory -Force -Path $logRoot | Out-Null
    $stdoutPath = Join-Path $logRoot "$runtimeDigest-$runId.stdout.log"
    $stderrPath = Join-Path $logRoot "$runtimeDigest-$runId.stderr.log"
    $removeLogs = $false
    try {
        $lease = Get-Cde2WorkerLease
        $wslArguments = Get-Cde2RuntimeArguments -RuntimeAction "start" -RunId $runId
        $commandLine = ($wslArguments | ForEach-Object { ConvertTo-Cde2NativeArgument ([string]$_) }) -join ' '
        $process = Start-Process `
            -FilePath (Get-Command wsl.exe -ErrorAction Stop).Source `
            -ArgumentList $commandLine `
            -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath `
            -WindowStyle Hidden `
            -PassThru
        $deadline = [DateTime]::UtcNow.AddMinutes(3)
        $ready = $false
        while ($true) {
            $stdout = Read-Cde2Log -Path $stdoutPath
            if (-not $ready -and $stdout.Contains("complete demo is ready")) {
                $ready = $true
                $operatorMatch = [Regex]::Match($stdout, 'http://127\.0\.0\.1:8787/#token=[A-Za-z0-9_-]+')
                $operatorUrl = if ($operatorMatch.Success) { $operatorMatch.Value } else { "http://127.0.0.1:8787" }
                Write-Host "[start] Dashboard: http://127.0.0.1:8788" -ForegroundColor Green
                Write-Host "[start] Operator:  $operatorUrl" -ForegroundColor Green
                Write-Host "[start] Runtime:   $runtimeDigest"
                Write-Host "[start] Jolt events remain in Jolt/Operator logs; they are not forwarded to the Dashboard yet."
                if (-not $NoBrowser) { Start-Process "http://127.0.0.1:8788" }
                Write-Host "[start] Press Ctrl+C to stop components owned by this run."
            }
            $process.Refresh()
            if ($process.HasExited) { break }
            if (-not $ready -and [DateTime]::UtcNow -ge $deadline) {
                throw "The installed CDE2 demo did not become ready within 180 seconds."
            }
            Start-Sleep -Milliseconds 250
        }
        $process.Refresh()
        if ($process.ExitCode -ne 0) {
            $detail = (Read-Cde2Log -Path $stderrPath).Trim()
            if ([string]::IsNullOrWhiteSpace($detail)) { $detail = "no stderr detail" }
            throw "The installed WSL runtime exited with code $($process.ExitCode): $detail"
        }
        if (-not $ready) { throw "The installed WSL runtime exited before reporting readiness." }
        $removeLogs = $true
    }
    finally {
        if ($process -and -not $process.HasExited) {
            try { Invoke-Cde2RuntimeWsl -RuntimeAction "stop" -RunId $runId } catch { Write-Warning $_ }
            try { Wait-Process -Id $process.Id -Timeout 20 -ErrorAction Stop }
            catch {
                $process.Refresh()
                if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
            }
        }
        if ($lease -and $lease.created -eq $true -and $lease.owned -eq $true) {
            try { Invoke-Cde2Worker -WorkerAction "stop" } catch { Write-Warning $_ }
        }
        if ($removeLogs) {
            Remove-Item -LiteralPath $stdoutPath, $stderrPath -Force -ErrorAction SilentlyContinue
        }
        else {
            Write-Warning "Runtime logs were retained for diagnosis: $stdoutPath ; $stderrPath"
        }
    }
}

function Invoke-Cde2InstalledStop {
    $failures = New-Object System.Collections.Generic.List[string]
    try { Invoke-Cde2RuntimeWsl -RuntimeAction "stop" } catch { $failures.Add($_.Exception.Message) }
    try { Invoke-Cde2Worker -WorkerAction "stop" } catch { $failures.Add($_.Exception.Message) }
    if ($failures.Count -ne 0) {
        throw "One or more installed CDE2 components could not be stopped:`n  $($failures -join "`n  ")"
    }
    Write-Host "[stop] components owned by runtime $runtimeDigest are stopped"
}

switch ($Action) {
    "doctor" { Invoke-Cde2InstalledDoctor }
    "start" { Invoke-Cde2InstalledStart }
    "stop" { Invoke-Cde2InstalledStop }
    "version" {
        Write-Host "CDE2 installed runtime"
        Write-Host "  runtime: $runtimeDigest"
        Write-Host "  source:  $($record.sourceDigest)"
        Write-Host "  config:  $configuration"
        Write-Host "  created: $($record.createdUtc)"
        Write-Host "  payload: $payloadRoot"
        Write-Host "  data:    $DataRoot"
        Write-Host "  temp:    $TempRoot"
        Write-Host "  ephemeris: $EphemerisRoot"
    }
}
