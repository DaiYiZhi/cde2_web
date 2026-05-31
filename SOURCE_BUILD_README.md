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
- building JoltConsumer from `JoltPhysics-master/Build` for collision/event runtime work
- validating the JSONL and binary stream protocols
- running the web dashboard against live REBOUND output or `CDE2TRK1` rail
  streams

It does not mean building an Unreal host project.

## Minimal Local Build

```powershell
cd C:\Users\29863\OneDrive\Desktop\cde2_web
.\.conda\python.exe -m pip install -r requirements.txt
.\.conda\python.exe -m pip install -e rebound-main
```

Validate:

```powershell
.\.conda\python.exe -c "import rebound; print(rebound.__version__, rebound.__file__)"
.\.conda\python.exe -m py_compile dashboard.py data_feed.py orbital.py rebound_to_jolt.py
```

## JoltConsumer Build

JoltConsumer is required for the intended collision/event runtime. It receives REBOUND trajectories, drives Jolt bodies, and must be extended/validated to emit collision or proximity events for the dashboard and future encounter/docking scene.

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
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

Current web runtime features include GridStack panel drag/resize layout,
synchronized popout viewer windows, retained history/future snapshot hydration,
session-local visual geometry metadata, and rail-mode dynamic overlay bodies
driven by `rails_to_jolt.py --dynamic-backend rebound`.

## Files To Avoid In This Repo

Do not add these to cde2_web:

- `UE5Plugin/`
- `UnrealJolt/`
- `rebound_unreal_bridge.py`
- `test_rebound_unreal_bridge*.py`
- Unreal packaging/deployment scripts
- generated Unreal project files

Those belong in `cde2_unreal`.
