param(
    [string]$WorkspaceRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path,
    [string]$Version = (Get-Date -Format "yyyyMMdd-HHmmss"),
    [string]$PackageRoot = ""
)

$ErrorActionPreference = "Stop"

$WorkspaceRoot = (Resolve-Path -LiteralPath $WorkspaceRoot).Path
if ([string]::IsNullOrWhiteSpace($PackageRoot)) {
    $PackageRoot = Join-Path $WorkspaceRoot "dist"
}

$PackageRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PackageRoot)
$StageRoot = Join-Path $WorkspaceRoot "temp\package-stage"
$StageDir = Join-Path $StageRoot "CDE2_SourceBuild"
$ZipPath = Join-Path $PackageRoot "CDE2_SourceBuild-$Version.zip"

New-Item -ItemType Directory -Force -Path $PackageRoot, $StageRoot | Out-Null
if (Test-Path -LiteralPath $StageDir) {
    Remove-Item -LiteralPath $StageDir -Recurse -Force
}

New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

try {
    & robocopy $WorkspaceRoot $StageDir /E `
        /XD .git .conda .venv .vs .vscode __pycache__ temp dist CDE2_SourceBuild *.egg-info `
            Intermediate Binaries Saved DerivedDataCache lib-debug lib-development lib-shipping lib-test `
        /XF *.pyc *.pyo *.pyd *.dll *.exe *.lib *.exp *.obj *.ilk *.pdb *.idb *.tlog *.lastbuildstate *.log *.tmp | Out-Host
    if ($LASTEXITCODE -gt 7) {
        throw "robocopy failed while staging source package with exit code $LASTEXITCODE"
    }

    if (Test-Path -LiteralPath $ZipPath) {
        Remove-Item -LiteralPath $ZipPath -Force
    }

    Compress-Archive -LiteralPath $StageDir -DestinationPath $ZipPath -CompressionLevel Optimal
    Write-Host "[package] Wrote $ZipPath"
}
finally {
    Remove-Item -LiteralPath $StageDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $StageRoot -Force -ErrorAction SilentlyContinue
    $TempRoot = Split-Path -Parent $StageRoot
    if ((Test-Path -LiteralPath $TempRoot) -and -not (Get-ChildItem -LiteralPath $TempRoot -Force -ErrorAction SilentlyContinue)) {
        Remove-Item -LiteralPath $TempRoot -Force -ErrorAction SilentlyContinue
    }
}
