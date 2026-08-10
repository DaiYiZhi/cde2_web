param(
    [string]$CondaExe = "",
    [string]$EnvironmentName = "cde2-gmat-worker",
    [string]$EnvironmentPrefix = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$projectParent = Split-Path -Parent $root

if ([string]::IsNullOrWhiteSpace($EnvironmentPrefix)) {
    $EnvironmentPrefix = Join-Path $projectParent "runtime-config\conda-envs\$EnvironmentName"
}
$EnvironmentPrefix = [System.IO.Path]::GetFullPath($EnvironmentPrefix)
$rootWithSeparator = [System.IO.Path]::GetFullPath($root).TrimEnd('\') + '\'
if ($EnvironmentPrefix.StartsWith($rootWithSeparator, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "The GMAT worker Conda environment must live outside the checkout: $EnvironmentPrefix"
}
if ($EnvironmentPrefix.IndexOf("\OneDrive\", [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
    throw "The GMAT worker Conda environment must not live in OneDrive: $EnvironmentPrefix"
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $EnvironmentPrefix) | Out-Null

if (-not $CondaExe) {
    $command = Get-Command conda.exe -ErrorAction SilentlyContinue
    if ($command) {
        $CondaExe = $command.Source
    } else {
        $candidates = @(
            (Join-Path $env:USERPROFILE "anaconda3\Scripts\conda.exe"),
            (Join-Path $env:USERPROFILE "miniconda3\Scripts\conda.exe"),
            (Join-Path $env:LOCALAPPDATA "miniconda3\Scripts\conda.exe")
        )
        $CondaExe = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
}
if (-not $CondaExe -or -not (Test-Path -LiteralPath $CondaExe)) {
    throw "Official Anaconda/Miniconda conda.exe was not found. Install it under the current user or pass -CondaExe."
}

$EnvironmentFile = Join-Path $root "environment-gmat-worker.yml"
if (-not (Test-Path -LiteralPath $EnvironmentFile)) {
    throw "GMAT worker Conda specification not found: $EnvironmentFile"
}

# The YAML locks conda-forge plus nodefaults. Using env update here both creates
# and converges the explicit prefix without depending on machine-level envs_dirs
# or PowerShell 5.1's native array argument expansion.
$CondaArguments = @(
    "env", "update",
    "--prefix", $EnvironmentPrefix,
    "--file", $EnvironmentFile,
    "--prune"
)
$CondaProcess = Start-Process -FilePath $CondaExe -ArgumentList $CondaArguments -NoNewWindow -Wait -PassThru
if ($CondaProcess.ExitCode -ne 0) {
    throw "Failed to create Conda environment at '$EnvironmentPrefix'."
}

$WorkerPython = Join-Path $EnvironmentPrefix "python.exe"
if (-not (Test-Path -LiteralPath $WorkerPython)) {
    throw "Conda environment did not produce Python: $WorkerPython"
}
$PythonProbe = "sys=__import__('sys');aiohttp=__import__('aiohttp');numpy=__import__('numpy');print(sys.executable);print(sys.version);print('aiohttp',aiohttp.__version__);print('numpy',numpy.__version__);sys.exit(sys.version_info[:2]!=(3,11))"
$ProbeProcess = Start-Process -FilePath $WorkerPython -ArgumentList @("-c", $PythonProbe) -NoNewWindow -Wait -PassThru
if ($ProbeProcess.ExitCode -ne 0) {
    throw "Conda environment '$EnvironmentPrefix' failed its Python 3.11 import check."
}

$GmatCheck = Start-Process `
    -FilePath $WorkerPython `
    -ArgumentList @("scripts/download_gmat.py", "--check") `
    -WorkingDirectory $root `
    -NoNewWindow `
    -Wait `
    -PassThru
if ($GmatCheck.ExitCode -ne 0) {
    throw "GMAT runtime validation failed. Copy R2026a into third_party\gmat\R2026a before starting the worker."
}

Write-Host "GMAT worker environment is ready: $EnvironmentPrefix"
