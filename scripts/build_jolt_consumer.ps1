param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Debug",
    [string]$Python = ""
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

& $Python (Join-Path $WorkspaceRoot "scripts\dev.py") `
    --root $WorkspaceRoot `
    build-jolt `
    --config $Config
if ($LASTEXITCODE -ne 0) {
    throw "JoltConsumer build failed with exit code $LASTEXITCODE"
}
