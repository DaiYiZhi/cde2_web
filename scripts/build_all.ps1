[CmdletBinding()]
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
if (-not [string]::IsNullOrWhiteSpace($Python)) {
    throw "-Python is no longer supported. Build, test, and package commands must run in Debian WSL with the cde2-wsl environment."
}

$WslRunner = Join-Path $WorkspaceRoot "tools\wsl-run.ps1"
$Steps = New-Object System.Collections.Generic.List[object]

function Invoke-Step {
    param(
        [string]$Name,
        [scriptblock]$Block
    )

    $Start = Get-Date
    Write-Host ""
    Write-Host "== $Name =="
    try {
        & $Block
        $Steps.Add([pscustomobject]@{
            name = $Name
            status = "ok"
            seconds = [math]::Round(((Get-Date) - $Start).TotalSeconds, 3)
        })
    }
    catch {
        $Steps.Add([pscustomobject]@{
            name = $Name
            status = "failed"
            seconds = [math]::Round(((Get-Date) - $Start).TotalSeconds, 3)
            error = $_.Exception.Message
        })
        throw
    }
}

function Invoke-WslDev {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter(Mandatory = $true)]
        [string]$FailureLabel
    )

    & $WslRunner -WorkspaceRoot $WorkspaceRoot -DevArguments $Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$FailureLabel failed with exit code $LASTEXITCODE"
    }
}

try {
    Invoke-Step "bootstrap Python packages in WSL" {
        if (-not $WithReboundX) {
            Write-Host "[build-all] The canonical bootstrap installs both REBOUND and REBOUNDx."
        }
        Invoke-WslDev -Arguments @("bootstrap-python") -FailureLabel "Python bootstrap"
    }

    Invoke-Step "bootstrap frontend packages in WSL" {
        Invoke-WslDev -Arguments @("bootstrap-frontend") -FailureLabel "Frontend bootstrap"
    }

    Invoke-Step "build frontend in WSL" {
        Invoke-WslDev -Arguments @("build-frontend") -FailureLabel "Frontend build"
    }

    if (-not $SkipJoltConsumer) {
        Invoke-Step "build JoltConsumer in WSL" {
            Invoke-WslDev `
                -Arguments @("build-jolt", "--config", $Config) `
                -FailureLabel "JoltConsumer build"
        }
    }

    if (-not $SkipTests) {
        Invoke-Step "run tests in WSL" {
            $TestArguments = @("test", "--config", $Config)
            if ($FullTests) {
                $TestArguments += "--full"
            }
            Invoke-WslDev -Arguments $TestArguments -FailureLabel "Tests"
        }
    }

    if ($Package) {
        Invoke-Step "package source in WSL" {
            & (Join-Path $WorkspaceRoot "scripts\package_source.ps1") `
                -WorkspaceRoot $WorkspaceRoot
            if ($LASTEXITCODE -ne 0) {
                throw "Source package failed with exit code $LASTEXITCODE"
            }
        }
    }
}
finally {
    Write-Host ""
    Write-Host "[build-all] Debian WSL / cde2-wsl summary"
    $Steps | Format-Table -AutoSize | Out-Host
}
