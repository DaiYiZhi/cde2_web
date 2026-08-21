param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Debug"
)

$ErrorActionPreference = "Stop"
$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$SourceDir = Join-Path $WorkspaceRoot "JoltPhysics-master\Build"
$BuildDir = Join-Path $WorkspaceRoot "temp\build\jolt-consumer"
$CanonicalExe = Join-Path $BuildDir "$Config\JoltConsumer.exe"
$CMake = Get-Command cmake -ErrorAction SilentlyContinue

if (-not $CMake) { throw "cmake was not found on PATH" }
if (-not (Test-Path -LiteralPath $SourceDir)) { throw "Jolt CMake source directory not found: $SourceDir" }

New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
if (Test-Path -LiteralPath $CanonicalExe) { Remove-Item -LiteralPath $CanonicalExe -Force }

$ConfigureArgs = @(
    "-S", $SourceDir,
    "-B", $BuildDir,
    "-DCMAKE_BUILD_TYPE=$Config",
    "-DJPH_USE_DX12=OFF",
    "-DJPH_USE_VK=OFF",
    "-DJPH_USE_CPU_COMPUTE=OFF",
    "-DCPP_EXCEPTIONS_ENABLED=ON",
    "-DTARGET_UNIT_TESTS=OFF",
    "-DTARGET_HELLO_WORLD=OFF",
    "-DTARGET_PERFORMANCE_TEST=OFF",
    "-DTARGET_JOLT_CONSUMER=ON",
    "-DTARGET_SAMPLES=OFF",
    "-DTARGET_VIEWER=OFF"
)
& $CMake.Source @ConfigureArgs
if ($LASTEXITCODE -ne 0) { throw "CMake configure failed with exit code $LASTEXITCODE" }

& $CMake.Source --build $BuildDir --target JoltConsumer --config $Config --parallel
if ($LASTEXITCODE -ne 0) { throw "CMake build failed with exit code $LASTEXITCODE" }

$Candidates = @($CanonicalExe, (Join-Path $BuildDir "JoltConsumer.exe"))
$BuiltExe = $Candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $BuiltExe) { throw "JoltConsumer.exe was not produced in: $($Candidates -join ', ')" }
if ([IO.Path]::GetFullPath($BuiltExe) -ne [IO.Path]::GetFullPath($CanonicalExe)) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $CanonicalExe) | Out-Null
    Copy-Item -LiteralPath $BuiltExe -Destination $CanonicalExe -Force
}
Write-Host "Built JoltConsumer at $CanonicalExe"
