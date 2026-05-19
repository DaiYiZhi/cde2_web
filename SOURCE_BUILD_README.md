# CDE2 Source Build

This directory is a source-distribution layout for CDE2.

## Quick Build

From PowerShell:

```powershell
.\scripts\build_all.ps1
```

Default behavior:

- creates `.venv`
- installs REBOUND from `rebound-main`
- builds `JoltConsumer`
- runs the quick Python bridge tests
- writes `temp/logs/source_build_report.json`

## UE Plugin Validation

To also compile a temporary Unreal host project with `UnrealJolt` and
`CDE2ReboundUnrealJolt`:

```powershell
.\scripts\build_all.ps1 -WithUE -UnrealRoot "D:\UnrealEngine\UE_5.7"
```

If `-UnrealRoot` is omitted, the script checks `UE_ROOT`, `UNREAL_ROOT`, and
common Epic/Unreal install paths.

## Full Test And Package

```powershell
.\scripts\build_all.ps1 -FullTests -Package
```

The source zip is written under `dist/`.

## Optional REBOUNDx

REBOUNDx is optional in this source package:

```powershell
.\scripts\build_all.ps1 -WithReboundX
```

On Windows/MSVC, REBOUNDx may need extra compiler work for C99 features, so it
is not part of the default acceptance path.

## Runtime

Start the UE bridge:

```powershell
.\.venv\Scripts\python.exe rebound_unreal_bridge.py --engine rebound
```

Or use a precomputed massive-body ephemeris:

```powershell
.\.venv\Scripts\python.exe rebound_unreal_bridge.py --engine ephemeris --ephemeris-cache path\to\sources.eph
```
