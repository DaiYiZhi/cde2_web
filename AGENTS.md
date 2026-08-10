# AGENTS.md - cde2_web workspace

cde2_web is the web dashboard and local physics runtime repo for CDE2. The repository root is a normal git repository.

Unreal-specific code is intentionally out of scope here. Keep UE plugins, Unreal bridge services, and UnrealJolt integration work in `cde2_unreal`.

This file, `README.md`, `BUILD_GUIDE.md`, and `docs/wsl_development.md` are the
post-cutover operational authority. Any other note that tells a new task to use
the repository-local Windows `.conda`, `config-v1.json`, a Windows
`JoltConsumer.exe`, or a live OneDrive checkout is legacy history and must not
be followed. Windows execution is limited to the dedicated GMAT worker unless
a later migration explicitly changes this boundary.

## Project Layout

| Path | Purpose |
|---|---|
| `dashboard.py` | Dashboard entry point; starts HTTP/WebSocket server and data feed |
| `server.py` | aiohttp static file and WebSocket server |
| `data_feed.py` | JSONL replay, TCP client, and TCP listener adapters |
| `orbital.py` | Pure-Python orbital element calculation |
| `grouping.py` | Body display classification |
| `gmat_future.py` | WSL future-prediction adapter with native fallback and Windows-worker bridge support |
| `time_basis.py` | GMAT UTCGregorian stream epoch parsing/formatting helpers |
| `runtime_timing.py` | Runtime time-scale, output FPS, pause, and control-port helpers |
| `launcher.py` | Loopback Web Operator entry point; binds to `127.0.0.1:8787` |
| `cde2_operator/` | Typed operator config, command construction, process supervision, and local API |
| `frontend/` | Strict TypeScript Vue 3/Pinia dashboard, typed Web Worker stream store, and Three.js viewer; build with Vite |
| `static/` | Built frontend assets served by `server.py` |
| `rebound_to_jolt.py` | JSONL REBOUND trajectory streamer used by the current dashboard path |
| `rails_to_jolt.py` | JSONL streamer for baked `CDE2TRK1` rail caches |
| `rebound_binary_stream.py` | Binary trajectory streamer used by the JoltConsumer runtime path |
| `JoltPhysics-master/JoltConsumer/` | Required collision/event runtime consumer; receives trajectories and runs Jolt bodies |
| `cde2_gmat_bridge/` | Authenticated loopback HTTP/JSON bridge shared by the WSL client and Windows GMAT worker |
| `scripts/download_gmat.py` | Downloads and validates NASA GMAT in the dedicated Windows worker checkout |
| `scripts/run_gmat_batch.py` | Windows-worker-only parallel runner for manually launched independent GMAT scripts |
| `scripts/download_spice_kernels.py` | Resumable NAIF/SPICE kernel downloader |
| `scripts/create_solar_system_from_spice.py` | Converts local BSP kernels into snapshots, REBOUND inputs, and rail caches |
| `scripts/create_many_body_input.py` | Generates reusable REBOUND input fixtures |
| `docs/gmat_parallel.md` | GMAT parallelization policy and NASA TechPort 17827 notes |
| `temp/inputs/` | Tracked reusable input fixtures |
| `test_*.py` | Root-level tests and protocol probes |
| `rebound-main/` | Vendored REBOUND source tree |
| `reboundx-main/` | Vendored REBOUNDx source tree |
| `JoltPhysics-master/` | Vendored JoltPhysics source tree |
| `environment-wsl.yml` | Named `cde2-wsl` Conda environment for the WSL primary runtime |
| `environment-gmat-worker.yml` | Windows Python 3.11 Conda specification for the GMAT worker-only runtime-config prefix |
| `third_party/gmat/` | Windows-worker-only NASA GMAT runtime; ignored by git |

## Main Runtime

Start the recommended local Web Operator:

```bash
conda activate cde2-wsl
python scripts/dev.py doctor --profile wsl
python launcher.py
```

Open `http://127.0.0.1:8787` in the Windows browser; the WSL launcher does not
own browser startup. The
Operator is a loopback-only, workflow-first control surface for Run, Jolt,
Ephemeris, GMAT, and component processes. Its normalized configuration lives at
`temp/operator/config-v2.wsl.json`. Closing the browser tab does not stop the
supervisor or child processes; use the explicit shutdown action or Ctrl+C in
the launching terminal to stop all managed processes.

The direct dashboard/streamer CLI path remains available:

Start the web dashboard:

```bash
python dashboard.py --listen 127.0.0.1:7777 --port 8788
```

Start realtime REBOUND streaming:

```bash
python rebound_to_jolt.py \
  --input temp/inputs/many_body_100.bin \
  --mode tcp \
  --host 127.0.0.1 \
  --port 7777 \
  --include-static-source \
  --realtime \
  --dt-out 0.1 \
  --t-end 3600
```

Open:

```text
http://localhost:8788
```

## Current Architecture

The dashboard now supports both live simulation streams and baked ephemeris rail streams.

- Large solar-system bodies should use local SPICE BSP data converted into `CDE2TRK1` rail caches. At runtime they are sampled as kinematic bodies or trigger volumes.
- Dynamic entities such as spacecraft, probes, debris, and player objects should remain runtime-driven by game logic, REBOUND, Jolt, or a dedicated flight-dynamics layer.
- NASA GMAT is hosted only by the independent Windows worker checkout under `third_party/gmat/R2026a`. The WSL runtime uses the authenticated `127.0.0.1:8791` bridge for health/version, future prediction, and finite burn; it never loads `gmatpy` or executes a Windows GMAT binary.
- NASA TechPort project 17827, "Parallel Enhancements of the General Mission Analysis Tool", is the reference for project-level GMAT parallelization. If a manual multicore study is needed, run `scripts/run_gmat_batch.py` only inside the Windows worker checkout; it is not a WSL Operator or bridge-v1 action.
- Repo-owned absolute time metadata uses optional `time_basis` with GMAT
  `UTCGregorian` in `epoch_utcgregorian`. Keep high-rate `time` / `t` as
  relative seconds for REBOUND, Jolt, rails, interpolation, and future trails;
  do not make Unix timestamps or ISO 8601 strings the primary public field.
- `rebound_to_jolt.py` can use `gmat_future.py` for dynamic-body future prediction with `--future-backend gmat` while preserving the browser `future_trails` packet format. Keep large SPICE/rail bodies on ephemeris rails; use GMAT future prediction for eligible metadata groups such as `ship`, `probe`, and `debris`.
- In rail mode, `rails_to_jolt.py --dynamic-backend rebound` is the default path for web-created dynamic overlay bodies. Rail bodies remain sampled kinematic ephemeris bodies; only dynamic overlays are propagated by REBOUND under rail-body external gravity. `rk4` and `constant` remain fallback/debug backends.
- Future-trail settings are live commands. Keep `future_max_points` caps and asynchronous rail future workers in place; do not reintroduce synchronous long-horizon RK4 prediction on the main stream loop.
- The browser dashboard is a strict TypeScript Vue 3 app built with Vite and Pinia. Incoming WebSocket packets are parsed and cached in `frontend/src/workers/streamStore.worker.ts`; Orbit View consumes typed-array frames in `ThreeOrbitView.vue` while Vue table updates run at a manually adjustable refresh rate. Edit frontend source under `frontend/`; use `npm run check` for strict type checking plus an isolated build, and use `npm run build` only when refreshing `static/`.
- Pinia boundaries are deliberate: `stream` owns WebSocket/worker/reconnect/snapshot transport, `workspace` owns persisted UI/layout/trajectory/popout state, `runtime` owns timing/seek/maneuver/create-body actions, and `events` owns the bounded event feed. Components must not send WebSocket payloads directly; typed commands route through `useStreamStore().sendCommand()`.
- Dashboard panels use the typed `PANEL_MANIFEST`. Desktop uses the persisted 12-column GridStack layout key `cde2.panelLayout.v3`; below 1024 px, Orbit View remains primary and tool panels move into a grouped tablet drawer. To add a panel, extend the `PanelDefinition` id union, add one manifest entry, and register the component in `App.vue`'s `componentMap` rather than creating separate desktop/tablet layouts.
- Popout viewer windows synchronize state through same-origin `BroadcastChannel` snapshots, including retained history, future trails, focus/reference body, units, projection, and camera state.
- Body viewer appearance is stored in `visual` metadata and is decoupled from collision shape. Supported geometries are sphere, box, cone, cylinder, capsule, and disk. Orientation supports velocity, reverse velocity, orbit normal, reverse normal, Euler angles, and `forward_axis` (`+x/-x/+y/-y/+z/-z`) for online geometry-axis debugging.
- `launcher.py` serves the primary local browser Operator on
  `127.0.0.1:8787`. Keep it loopback-only. The Run workflow coordinates
  dashboard and streamer readiness; Jolt, Ephemeris, GMAT, and Components keep
  their own validated command previews, process state, and bounded logs.
- WSL Operator configuration belongs in `temp/operator/config-v2.wsl.json`. Browser
  local storage is for UI preferences only; it is not the source of truth for
  runtime commands.
- Closing an Operator tab must not terminate managed processes. Explicit UI
  shutdown and terminal Ctrl+C are the clean all-process shutdown paths.

## JoltConsumer Role

JoltConsumer is a required runtime component for the project's intended collision/event architecture.

Current state:

- The dashboard can still connect directly to `rebound_to_jolt.py` JSONL for visualization and debugging.
- The future production event path must run through JoltConsumer or a successor Jolt-backed consumer.
- JoltConsumer currently receives trajectory frames and drives Jolt bodies; it will need to be extended to emit collision/proximity/encounter events back to the dashboard/event stream.

Intended architecture:

```text
REBOUND trajectory stream
  -> JoltConsumer
  -> Jolt sphere bodies / trigger volumes
  -> collision or proximity event
  -> dashboard event stream
  -> encounter/docking scene
```

## Event And Collision Policy

All future event triggering that depends on physical contact must use Jolt collision output as the authoritative source.

Rules:

- REBOUND is responsible for orbital integration and trajectory generation.
- Jolt is responsible for contact/collision detection that triggers gameplay or dashboard events.
- Dashboard event panels should display collision/event packets that originate from Jolt or a Jolt-derived consumer.
- Do not infer collision events in the dashboard by distance thresholds, orbit crossings, or table state.
- Do not treat REBOUND-only collision callbacks or `test_collision.py` collision logs as authoritative event triggers for production behavior.
- Test/replay fixtures may include synthetic collision packets, but document them as fixtures.

## Maneuver Control Roadmap

The next major feature area is browser-driven spacecraft/probe maneuver control.

Initial implementation guidance:

- Start with immediate impulsive `delta-v` commands for dynamic entities.
- Expose command input in the browser, but route the command through the dashboard to a runtime authority instead of mutating frontend state only.
- Support maneuver frames in this order: inertial first, selected-body-relative second, RTN radial/tangential/normal third.
- Keep large ephemeris rail bodies kinematic; do not apply maneuver commands to SPICE rail bodies.
- Use `rails_to_jolt.py` dynamic overlay bodies as the first backend target: they already have WebSocket command intake, source-index lookup, runtime state, and a REBOUND dynamic backend.
- A committed maneuver should update the runtime-owned dynamic state and then stream the updated state back to the dashboard. Frontend-only previews are allowed, but the committed burn must not live only in Vue/Three state.
- Preserve Jolt as the authority for collision/contact events after maneuvers.

Planned command flow:

```text
browser Maneuver panel
  -> dashboard command endpoint / WebSocket command
  -> dynamic-entity runtime
  -> state or velocity update
  -> stream update back to dashboard
  -> JoltConsumer collision/event runtime
```

Do not implement production maneuver effects as frontend-only visual offsets. Frontend previews are allowed, but committed burns must be sent to the runtime that owns the dynamic entity state.

## Protocols

The current dashboard visualization path is JSONL:

```text
rebound_to_jolt.py -> TCP JSONL -> dashboard.py -> browser WebSocket
```

Future trajectory visualization is carried by optional `future_trails` JSONL packets. The native predictor uses a copied REBOUND simulation; the GMAT predictor uses `gmat_future.py` and should be enabled through `--future-backend gmat` only for dynamic entities with known physical units and a clear central body.

`create_bodies` / dashboard `init` packets may carry optional stream-level `time_basis` metadata:

```json
{
  "time_basis": {
    "type": "seconds_since_epoch",
    "unit": "s",
    "epoch_utcgregorian": "21 May 2026 00:00:00.000",
    "epoch_et_seconds_tdb": 832723269.183,
    "source": "spice"
  }
}
```

If `time_basis` is absent, the UI falls back to relative `t`. Snapshots,
future-trail points, REBOUND/Jolt integration, and binary protocol frames remain
relative-time data.

The current dashboard/runtime handoff is summarized in `docs/current_progress.md`; read it before starting maneuver-control work.

The required collision/event runtime path uses JoltConsumer:

```text
rebound_binary_stream.py -> temp/bin/linux/Release/JoltConsumer
```

## Build And Test

Use the active named `cde2-wsl` Conda environment from the WSL-native checkout:

```bash
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

npm run check runs strict Vue/TypeScript checking and writes its isolated build
only to temp/test-output/frontend-build/.
npm run test:frontend keeps Playwright reports and artifacts under
temp/test-output/.
npm run build refreshes the tracked deployable assets under static/.
The old PowerShell build/test wrappers are compatibility artifacts, not the
canonical WSL workflow and not evidence of a supported Windows frontend/Jolt
runtime. Python bytecode, native build trees, test outputs, caches, and logs
remain under `temp/`.

The optional GMAT runtime check runs only in the Windows worker checkout:

```powershell
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

Optional collision fixture smoke test:

```bash
python test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

If REBOUND import fails:

```bash
python scripts/dev.py bootstrap-python
```

Build paths are checkout-relative. CMake selects the installed WSL toolchain,
all repository scratch data belongs under `temp/`, and `scripts/dev.py` exits
nonzero on child failures. No supported Windows full-runtime, ICX, or Unreal
build entry remains in this repository.

## Git Rules

Tracked:

- source files
- docs
- static web assets
- vendored source trees
- `temp/inputs/`

Ignored:

- `.conda/` (ignored legacy Windows environment; do not recreate or reuse)
- `third_party/gmat/` (Windows worker checkout only)
- `temp/streams/`
- `temp/test-output/`
- `temp/build/`
- `temp/vite-cache/`
- `temp/pycache/`
- `temp/operator/`
- `temp/gmat-maneuver/`
- `temp/package-stage/`
- `temp/logs/`

## Do Not Add Here

- Unreal plugins
- Unreal host projects
- `rebound_unreal_bridge.py`
- `test_rebound_unreal_bridge*.py`
- Unreal packaging/deployment scripts

Those files belong in `cde2_unreal`.
