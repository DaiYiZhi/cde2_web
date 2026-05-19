# CLAUDE.md

This file provides guidance to Claude Code when working in cde2_web.

## Project Overview

cde2_web is a realtime orbital physics web dashboard. REBOUND N-body simulations stream over TCP as JSONL, an aiohttp WebSocket server broadcasts frames to browsers, and a vanilla JS frontend renders body tables, a 3D Orbit View, and energy charts.

Data flow:

```text
REBOUND input (.bin)
  -> rebound_to_jolt.py
  -> TCP JSONL
  -> dashboard.py listener
  -> aiohttp WebSocket
  -> static/app.js
  -> canvas + tables
```

`JoltConsumer.exe` is required for the intended collision/event runtime. The current dashboard can connect directly to JSONL for visualization and debugging, but production proximity, collision, encounter, and docking-scene triggers must come from Jolt collision output through JoltConsumer or a successor Jolt-backed consumer.

## Event And Collision Policy

Physical contact events must be triggered by Jolt collision output.

Rules:

- REBOUND computes trajectories; it is not the production authority for collision-triggered events.
- Jolt is the authoritative contact/collision detector for event triggering.
- Dashboard event logs should consume Jolt-originated or Jolt-derived event packets.
- Do not infer production collision events from frontend distance checks, orbit crossings, or table state.
- `test_collision.py` collision logs are useful test fixtures, not production event authority.

## Common Commands

Use the repo-local Python runtime on Windows:

```powershell
.\.conda\python.exe -m pip install -r requirements.txt
.\.conda\python.exe -m pip install -e rebound-main
.\.conda\python.exe -m pip install -e reboundx-main
```

The REBOUNDx install is optional and requires REBOUND first.

Syntax checks:

```powershell
.\.conda\python.exe -m py_compile dashboard.py data_feed.py orbital.py rebound_to_jolt.py rebound_binary_stream.py
```

Project tests:

```powershell
.\.conda\python.exe test_binary_protocol.py
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

Start dashboard:

```powershell
.\.conda\python.exe dashboard.py --listen 127.0.0.1:7777 --port 8766
```

Stream REBOUND data:

```powershell
.\.conda\python.exe rebound_to_jolt.py --input temp\inputs\many_body_100.bin --mode tcp --host 127.0.0.1 --port 7777 --include-static-source --realtime --dt-out 0.1 --t-end 3600
```

Replay a JSONL file:

```powershell
.\.conda\python.exe dashboard.py --replay temp\test-output\collision_100_jolt.jsonl --speed 1 --port 8766
```

Generate test input fixtures:

```powershell
.\.conda\python.exe scripts\create_many_body_input.py --output temp\inputs\many_body_100.bin --n-bodies 100 --seed 42
```

Use `*_jolt.jsonl` files for dashboard replay, not `*_rebound.jsonl`.

## Architecture

### Backend

| File | Role |
|---|---|
| `dashboard.py` | CLI entry point for `--listen`, `--replay`, and `--connect`; computes derived acceleration/orbit fields and broadcasts frames |
| `server.py` | aiohttp HTTP + WebSocket server |
| `data_feed.py` | Packet parsing, JSONL replay, TCP server/client adapters |
| `orbital.py` | Classical orbital element calculation; intentionally has no REBOUND dependency |
| `grouping.py` | Body classification by mass/name |
| `rebound_to_jolt.py` | REBOUND to JSONL streamer |
| `rebound_binary_stream.py` | Binary protocol streamer for the JoltConsumer runtime path |

### Frontend

`static/` is served as-is by aiohttp. There is no TypeScript or bundler.

| File | Role |
|---|---|
| `static/app.js` | WebSocket state machine, body table rendering, 3D Orbit View, Chart.js energy chart, event log |
| `static/index.html` | Single-page dashboard shell |
| `static/style.css` | Dashboard styling |

Frontend state:

- `state.bodies`: metadata from init
- `state.bodyState[idx]`: current position/velocity/acceleration state
- `state.bodyOrbit[idx]`: orbital elements
- `state.trails[idx]`: recent 3D trail history

## Vendored Libraries

- `rebound-main/`: REBOUND v4.6.0 source
- `reboundx-main/`: REBOUNDx v4.6.1 source
- `JoltPhysics-master/`: JoltPhysics source, required for JoltConsumer collision/event runtime work

## Key Conventions

- Python interpreter is `.conda/python.exe`.
- `.conda/` is ignored by git and should not be committed.
- `temp/inputs/` contains tracked reusable fixtures.
- `temp/streams/` and `temp/test-output/` are generated and ignored.
- This repo is part of a split workspace: `cde2_web` for web/runtime, `cde2_unreal` for Unreal work, and `CDE2_SourceBuild` for source-build staging.
- Do not add Unreal-specific files here.
