# Source Build Notes

This file records how cde2_web relates to source builds after the workspace split.

## Workspace Split

The old combined CDE2 workspace has been split into:

| Workspace | Purpose |
|---|---|
| `cde2_web` | Web dashboard, REBOUND runtime, JSONL/binary streamers, reusable tests |
| `cde2_unreal` | Unreal plugins, Unreal bridge services, UnrealJolt integration |
| `CDE2_SourceBuild` | Separate source-build staging workspace |

cde2_web should not grow new Unreal-specific files. If a change mentions UE, Unreal, Actor components, or UnrealJolt plugins, it belongs in `cde2_unreal`.

## What "Source Build" Means Here

For cde2_web, source build work means:

- building/installing local REBOUND from `rebound-main/`
- optionally building REBOUNDx from `reboundx-main/`
- building the deployable frontend under `static/`
- building JoltConsumer from `JoltPhysics-master/Build` for collision/event runtime work
- validating the JSONL and binary stream protocols
- running the web dashboard against live REBOUND output or `CDE2TRK1` rail
  streams
- optionally packaging the portable source tree under `dist/`

It does not mean building an Unreal host project. No supported ICX or Unreal
build entry remains in this repository; CMake selects the installed generator.

## Minimal Local Build

```powershell
cd path\to\cde2_web
npm ci
.\.conda\python.exe -m pip install -r requirements.txt
.\.conda\python.exe -m pip install -e rebound-main
```

Validate with the canonical development commands:

```powershell
npm run check
npm run test:frontend
.\scripts\run_tests.ps1 -Config Debug
.\scripts\build_jolt_consumer.ps1 -Config Debug
npm run build
```

npm run check runs strict Vue/TypeScript checking and writes its isolated build
only to temp/test-output/frontend-build/.
npm run test:frontend writes Playwright reports and artifacts under
temp/test-output/.
npm run build refreshes the tracked deployable assets under static/.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.

For the complete setup, deploy build, native build, test, and package flow:

```powershell
.\scripts\build_all.ps1 -Config Release -Package
```

The build report is `temp/logs/source_build_report.json`. Packaging stages
under `temp/package-stage/`, writes `dist/CDE2_SourceBuild-<Version>.zip`, and
excludes local dependency trees, third-party runtimes, scratch data, and native
products.

## JoltConsumer Runtime

JoltConsumer is required for the intended collision/event runtime. It receives REBOUND trajectories, drives Jolt bodies, and must be extended/validated to emit collision or proximity events for the dashboard and future encounter/docking scene.

The canonical Debug executable produced above is:

```text
temp\build\jolt-consumer\Debug\JoltConsumer.exe
```

Then run a binary stream:

```powershell
.\.conda\python.exe rebound_binary_stream.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime
```

## Web Runtime Smoke Test

Terminal 1:

```powershell
.\.conda\python.exe dashboard.py --listen 127.0.0.1:7777 --port 8766
```

Terminal 2:

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime `
  --dt-out 0.1 `
  --t-end 60
```

Open:

```text
http://localhost:8766
```

Expected:

- WebSocket status is connected
- body count is 100
- table updates continuously
- Orbit View draws 3D trajectories

Current web runtime features include a typed Vue/Pinia frontend, persisted
`cde2.panelLayout.v3` GridStack panels, a grouped tablet drawer, synchronized
popout viewer windows, retained history/future snapshot hydration, session-local
visual geometry metadata, and rail-mode dynamic overlay bodies driven by
`rails_to_jolt.py --dynamic-backend rebound`.

## Files To Avoid In This Repo

Do not add these to cde2_web:

- `UE5Plugin/`
- `UnrealJolt/`
- `rebound_unreal_bridge.py`
- `test_rebound_unreal_bridge*.py`
- Unreal packaging/deployment scripts
- generated Unreal project files

Those belong in `cde2_unreal`.
