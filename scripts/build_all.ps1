param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Release",
    [string]$Python = "",
    [string]$Generator = "",
    [string]$UnrealRoot = "",
    [switch]$WithUE,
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

function Resolve-CMakeGenerator {
    param([string]$Requested)
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        return $Requested
    }

    $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (Test-Path -LiteralPath $vswhere) {
        $version = & $vswhere -latest -products * -requires Microsoft.Component.MSBuild -property installationVersion
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($version)) {
            $major = [int]($version.Split(".")[0])
            if ($major -ge 18) { return "Visual Studio 18 2026" }
            if ($major -ge 17) { return "Visual Studio 17 2022" }
        }
    }

    if (Test-Path -LiteralPath "C:\Program Files\Microsoft Visual Studio\18") { return "Visual Studio 18 2026" }
    return "Visual Studio 17 2022"
}

function Resolve-UnrealRoot {
    param([string]$Requested)
    $candidates = @()
    if (-not [string]::IsNullOrWhiteSpace($Requested)) { $candidates += $Requested }
    if (-not [string]::IsNullOrWhiteSpace($env:UE_ROOT)) { $candidates += $env:UE_ROOT }
    if (-not [string]::IsNullOrWhiteSpace($env:UNREAL_ROOT)) { $candidates += $env:UNREAL_ROOT }
    $candidates += @(
        "D:\UnrealEngine\UE_5.7",
        "D:\UnrealEngine\UE_5.6",
        "D:\UnrealEngine\UE_5.5",
        "C:\Program Files\Epic Games\UE_5.7",
        "C:\Program Files\Epic Games\UE_5.6",
        "C:\Program Files\Epic Games\UE_5.5"
    )

    $epicRoot = "C:\Program Files\Epic Games"
    if (Test-Path -LiteralPath $epicRoot) {
        $candidates += Get-ChildItem -LiteralPath $epicRoot -Directory -Filter "UE_*" |
            Sort-Object Name -Descending |
            ForEach-Object { $_.FullName }
    }

    foreach ($candidate in $candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        $ubt = Join-Path $candidate "Engine\Binaries\DotNET\UnrealBuildTool\UnrealBuildTool.dll"
        if (Test-Path -LiteralPath $ubt) { return (Resolve-Path -LiteralPath $candidate).Path }
    }
    return ""
}

$resolvedGenerator = Resolve-CMakeGenerator $Generator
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

    if (-not $SkipJoltConsumer) {
        Invoke-Step "build JoltConsumer" {
            & (Join-Path $WorkspaceRoot "scripts\build_jolt_consumer.ps1") `
                -WorkspaceRoot $WorkspaceRoot `
                -Generator $resolvedGenerator `
                -Config $Config
        }
    }

    if ($WithUE) {
        $resolvedUnrealRoot = Resolve-UnrealRoot $UnrealRoot
        if ([string]::IsNullOrWhiteSpace($resolvedUnrealRoot)) {
            throw "Unreal Engine root was not found. Pass -UnrealRoot or set UE_ROOT."
        }
        Invoke-Step "build UE adapter host" {
            & (Join-Path $WorkspaceRoot "scripts\test_cde2_unrealjolt_adapter.ps1") `
                -WorkspaceRoot $WorkspaceRoot `
                -UnrealRoot $resolvedUnrealRoot `
                -Configuration "Development"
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
        cmake_generator = $resolvedGenerator
        with_ue = [bool]$WithUE
        with_reboundx = [bool]$WithReboundX
        timestamp = (Get-Date).ToString("o")
        steps = $steps
    }
    $reportPath = Join-Path $ReportDir "source_build_report.json"
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding UTF8
    Write-Host ""
    Write-Host "[build-all] Report: $reportPath"
}
