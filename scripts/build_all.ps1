param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [string]$Python = "",
    [switch]$WithReboundX,
    [switch]$SkipJoltConsumer,
    [switch]$SkipTests,
    [switch]$FullTests,
    [switch]$Package
)

$ErrorActionPreference = "Stop"

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$ReportDir = Join-Path $WorkspaceRoot "temp\logs"
New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null

$steps = New-Object System.Collections.Generic.List[object]

function Invoke-Step {
    param(
        [string]$Name,
        [scriptblock]$Block
    )
    $start = Get-Date
    Write-Host ""
    Write-Host "== $Name =="
    try {
        & $Block
        $steps.Add([pscustomobject]@{
            name = $Name
            status = "ok"
            seconds = [math]::Round(((Get-Date) - $start).TotalSeconds, 3)
        })
    }
    catch {
        $steps.Add([pscustomobject]@{
            name = $Name
            status = "failed"
            seconds = [math]::Round(((Get-Date) - $start).TotalSeconds, 3)
            error = $_.Exception.Message
        })
        throw
    }
}

function Resolve-DevPython {
    param([string]$Requested)
    if (-not [string]::IsNullOrWhiteSpace($Requested)) { return $Requested }
    if ($env:CONDA_PREFIX) {
        $ActiveCondaPython = Join-Path $env:CONDA_PREFIX "python.exe"
        if (Test-Path -LiteralPath $ActiveCondaPython) { return $ActiveCondaPython }
    }
    $RepoCondaPython = Join-Path $WorkspaceRoot ".conda\python.exe"
    if (Test-Path -LiteralPath $RepoCondaPython) { return $RepoCondaPython }
    $PythonCommand = Get-Command python.exe, python -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $PythonCommand) { throw "python was not found; activate the project Conda environment first" }
    return $PythonCommand.Source
}

$DevPython = Resolve-DevPython -Requested $Python

try {
    Invoke-Step "setup python + REBOUND" {
        & (Join-Path $WorkspaceRoot "scripts\setup_python_env.ps1") `
            -WorkspaceRoot $WorkspaceRoot `
            -Python $DevPython `
            -WithReboundX:$WithReboundX
    }

    Invoke-Step "build frontend" {
        & $DevPython (Join-Path $WorkspaceRoot "scripts\dev.py") `
            --root $WorkspaceRoot `
            build-frontend
        if ($LASTEXITCODE -ne 0) {
            throw "frontend build failed with exit code $LASTEXITCODE"
        }
    }

    if (-not $SkipJoltConsumer) {
        Invoke-Step "build JoltConsumer" {
            & $DevPython (Join-Path $WorkspaceRoot "scripts\dev.py") `
                --root $WorkspaceRoot `
                build-jolt `
                --config $Config
            if ($LASTEXITCODE -ne 0) {
                throw "JoltConsumer build failed with exit code $LASTEXITCODE"
            }
        }
    }

    if (-not $SkipTests) {
        Invoke-Step "run tests" {
            $TestArguments = @(
                (Join-Path $WorkspaceRoot "scripts\dev.py"),
                "--root", $WorkspaceRoot,
                "test",
                "--config", $Config
            )
            if ($FullTests) { $TestArguments += "--full" }
            & $DevPython @TestArguments
            if ($LASTEXITCODE -ne 0) {
                throw "tests failed with exit code $LASTEXITCODE"
            }
        }
    }

    if ($Package) {
        Invoke-Step "package source" {
            & (Join-Path $WorkspaceRoot "scripts\package_source.ps1") `
                -WorkspaceRoot $WorkspaceRoot
        }
    }
}
finally {
    $report = [pscustomobject]@{
        workspace = $WorkspaceRoot
        config = $Config
        with_reboundx = [bool]$WithReboundX
        timestamp = (Get-Date).ToString("o")
        steps = $steps
    }
    $reportPath = Join-Path $ReportDir "source_build_report.json"
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding UTF8
    Write-Host ""
    Write-Host "[build-all] Report: $reportPath"
}
