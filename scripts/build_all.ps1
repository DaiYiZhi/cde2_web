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

try {
    Invoke-Step "setup python + REBOUND" {
        & (Join-Path $WorkspaceRoot "scripts\setup_python_env.ps1") `
            -WorkspaceRoot $WorkspaceRoot `
            -Python $Python `
            -WithReboundX:$WithReboundX
    }

    Invoke-Step "build frontend" {
        $Npm = (Get-Command npm.cmd -ErrorAction Stop).Source
        & $Npm --prefix $WorkspaceRoot run build
        if ($LASTEXITCODE -ne 0) {
            throw "npm run build failed with exit code $LASTEXITCODE"
        }
    }

    if (-not $SkipJoltConsumer) {
        Invoke-Step "build JoltConsumer" {
            & (Join-Path $WorkspaceRoot "scripts\build_jolt_consumer.ps1") -WorkspaceRoot $WorkspaceRoot -Config $Config
        }
    }

    if (-not $SkipTests) {
        Invoke-Step "run tests" {
            & (Join-Path $WorkspaceRoot "scripts\run_tests.ps1") `
                -WorkspaceRoot $WorkspaceRoot `
                -Config $Config `
                -Full:$FullTests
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
