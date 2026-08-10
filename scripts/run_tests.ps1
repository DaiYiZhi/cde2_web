param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Python = "",
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [switch]$Full
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path

if ([string]::IsNullOrWhiteSpace($Python)) {
    $Candidates = @(
        $(if ($env:CONDA_PREFIX) { Join-Path $env:CONDA_PREFIX "python.exe" }),
        (Join-Path $WorkspaceRoot ".conda\python.exe")
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    $Python = $Candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if ([string]::IsNullOrWhiteSpace($Python)) {
        $PythonCommand = Get-Command python.exe, python -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $PythonCommand) { throw "python was not found; activate the project environment first" }
        $Python = $PythonCommand.Source
    }
}

$Arguments = @(
    (Join-Path $WorkspaceRoot "scripts\dev.py"),
    "--root", $WorkspaceRoot,
    "test",
    "--config", $Config
)
if ($Full) { $Arguments += "--full" }

& $Python @Arguments
if ($LASTEXITCODE -ne 0) {
    throw "tests failed with exit code $LASTEXITCODE"
}
