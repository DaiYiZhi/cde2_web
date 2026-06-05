# cde2_web Build Guide

This guide covers the local Python runtime, REBOUND installation, required JoltConsumer build path for collision/event work, and validation commands for cde2_web.

## 1. Repository Scope

cde2_web is a git repository for:

- Browser dashboard and WebSocket server
- REBOUND realtime trajectory generation
- JSONL and binary stream tools
- GMAT UTCGregorian stream time-basis metadata for planning and GMAT calls
- Vendored REBOUND/REBOUNDx/Jolt source trees
- Reusable input fixtures under `temp/inputs/`

Unreal plugins and Unreal bridge code belong in `cde2_unreal`, not here.

## 2. Python Runtime

The copied `.conda` environment is the preferred runtime on this machine:

```powershell
.\.conda\python.exe --version
.\.conda\python.exe -c "import rebound; print(rebound.__version__)"
```

`.conda/` is ignored by git. It is useful locally, but do not commit it.

If you need to recreate the environment:

```powershell
conda create -p .\.conda python=3.11 numpy pytest aiohttp
.\.conda\python.exe -m pip install --upgrade pip setuptools wheel
.\.conda\python.exe -m pip install -e rebound-main
```

Optional REBOUNDx:

```powershell
.\.conda\python.exe -m pip install -e reboundx-main
```

## 3. Dashboard Dependencies

The dashboard uses:

- Python `aiohttp`
- Vue 3 + Vite frontend source under `frontend/`
- Three.js/WebGL for the 3D Orbit View
- built browser assets under `static/`

Install dependencies if needed:

```powershell
npm ci
npm run build
.\.conda\python.exe -m pip install -r requirements.txt
```

Run:

```powershell
.\.conda\python.exe dashboard.py --listen 127.0.0.1:7777 --port 8766
```

## 4. Realtime Stream Validation

Generate or verify the input fixture:

```powershell
.\.conda\python.exe scripts\create_many_body_input.py `
  --output temp\inputs\many_body_100.bin `
  --n-bodies 100
```

Validate that `rebound_to_jolt.py` can produce JSONL:

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input temp\inputs\many_body_100.bin `
  --mode file `
  --output temp\streams\probe.jsonl `
  --include-static-source `
  --t-end 0.1 `
  --dt-out 0.1
```

Expected result: a JSONL file containing `create_bodies`, two `snapshot` frames, and `end`.
If the input or CLI override provides an epoch, `create_bodies` may include
`time_basis`; the following `snapshot` frames should still use relative seconds.

Validate a rail-cache stream with the current dynamic overlay backend:

```powershell
.\.conda\python.exe rails_to_jolt.py `
  --input temp\rails\solar_system_de440.trk `
  --mode file `
  --output temp\streams\rails_probe.jsonl `
  --t-end 3600 `
  --dt-out 600 `
  --future-horizon 3600 `
  --future-samples 64 `
  --future-max-points 24000 `
  --dynamic-backend rebound
```

`--dynamic-backend rebound` applies only to web-created dynamic overlay bodies.
Rail bodies remain kinematic samples from the `.trk` file. Use `rk4` or
`constant` only for fallback/debug comparison.

Absolute-time metadata is low-frequency stream metadata only. Generated SPICE
snapshots, REBOUND sidecar metadata, and `CDE2TRK1` rail headers can carry
`time_basis.epoch_utcgregorian`, but the JSONL snapshot cadence and binary
protocol frame sizes should remain unchanged.

## 5. JoltConsumer Build

JoltConsumer is required for the intended collision/event runtime. The dashboard can currently connect directly to JSONL for visualization, but encounter, proximity, collision, and docking-scene events must come from Jolt collision output through JoltConsumer or a successor Jolt-backed consumer.

The current JoltConsumer may still need event-output work; build it before modifying or validating that runtime path.

Recommended script:

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
```

Manual CMake example:

```powershell
cmake -S JoltPhysics-master\Build `
  -B temp\build\jolt-consumer `
  -G "Visual Studio 17 2022" `
  -A x64

cmake --build temp\build\jolt-consumer --target JoltConsumer --config Debug --parallel
```

Output location depends on the generator and config, typically:

```text
temp\build\jolt-consumer\Debug\JoltConsumer.exe
```

## 6. Binary Stream Validation

Write a short binary trajectory file:

```powershell
.\.conda\python.exe rebound_binary_stream.py `
  --input temp\inputs\many_body_100.bin `
  --mode file `
  --output temp\streams\trajectory.bin `
  --include-static-source `
  --t-end 1 `
  --dt-out 0.1
```

For TCP validation, start `JoltConsumer.exe` first, then run:

```powershell
.\.conda\python.exe rebound_binary_stream.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime
```

## 7. Tests

Quick protocol and script checks:

```powershell
.\.conda\python.exe -m py_compile dashboard.py data_feed.py orbital.py gmat_future.py gmat_maneuver.py rebound_to_jolt.py rails_to_jolt.py rebound_binary_stream.py launcher.py future_wire.py runtime_timing.py time_basis.py scripts\create_solar_system_from_spice.py
.\.conda\python.exe test_time_basis.py
.\.conda\python.exe test_binary_protocol.py
.\.conda\python.exe test_runtime_timing.py
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

`test_collision.py` is a fixture/protocol test. Production physical-contact events must be triggered by Jolt collision output, not REBOUND-only collision callbacks.

REBOUND upstream tests:

```powershell
.\.conda\python.exe -m pytest rebound-main\rebound\tests\
```

## 8. Git Hygiene

Ignored:

- `.conda/`
- `temp/streams/`
- `temp/test-output/`
- `build/`, `out/`, native binaries, Python caches

Tracked:

- source files
- docs
- `temp/inputs/` fixtures
- Jolt `Build/` source configuration

Before committing:

```powershell
git status --short
git status --ignored --short
```
