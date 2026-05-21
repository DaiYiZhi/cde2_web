param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Generator = "Visual Studio 18 2026",
    [ValidateSet("Debug", "Release", "Distribution")]
    [string]$Config = "Debug"
)

$ErrorActionPreference = "Stop"

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
$SourceDir = Join-Path $WorkspaceRoot "JoltPhysics-master\Build"
$BuildDir = Join-Path $WorkspaceRoot "temp\build\jolt-consumer"

if (-not (Test-Path -LiteralPath $SourceDir)) {
    throw "Jolt CMake source directory not found: $SourceDir"
}

New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

cmake -S $SourceDir -B $BuildDir -G $Generator -A x64 `
    -DJPH_USE_DX12=OFF `
    -DJPH_USE_VK=OFF `
    -DJPH_USE_CPU_COMPUTE=OFF `
    -DCPP_EXCEPTIONS_ENABLED=ON `
    -DTARGET_UNIT_TESTS=OFF `
    -DTARGET_HELLO_WORLD=OFF `
    -DTARGET_PERFORMANCE_TEST=OFF `
    -DTARGET_JOLT_CONSUMER=ON `
    -DTARGET_SAMPLES=OFF `
    -DTARGET_VIEWER=OFF
if ($LASTEXITCODE -ne 0) {
    throw "CMake configure failed with exit code $LASTEXITCODE"
}

cmake --build $BuildDir --target JoltConsumer --config $Config --parallel
if ($LASTEXITCODE -ne 0) {
    throw "CMake build failed with exit code $LASTEXITCODE"
}

$ExePath = Join-Path $BuildDir "$Config\JoltConsumer.exe"
if (-not (Test-Path -LiteralPath $ExePath)) {
    throw "JoltConsumer.exe was not produced: $ExePath"
}
Write-Host "Built JoltConsumer at $ExePath"
