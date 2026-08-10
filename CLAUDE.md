# CLAUDE.md

This file provides guidance to Claude Code when working in cde2_web.

## Project Overview

cde2_web is a realtime orbital physics web dashboard and local mission-analysis
runtime workspace. REBOUND/Jolt streams drive the dashboard path, SPICE rail
caches drive large solar-system bodies, and NASA GMAT is a required companion
Windows-worker runtime for maneuver design and high-fidelity spacecraft/probe
analysis.

WSL2 is the primary development, build, and backend runtime. Keep the active
checkout under `/home/...`, not `/mnt/c`, and use the official Anaconda Distribution named
environment `cde2-wsl`. `launcher.py` is the primary local entry point. It
serves a workflow-first Web Operator only on `http://127.0.0.1:8787`, backed by
`cde2_operator/`. WSL Operator configuration is normalized to
`temp/operator/config-v2.wsl.json`. Keep this
surface loopback-only: it is a local process supervisor, not a remote control
service. Closing its browser tab leaves the supervisor and children running;
the explicit shutdown action or Ctrl+C in the launching terminal stops all
managed processes.

Data flow:

```text
REBOUND input (.bin)
  -> rebound_to_jolt.py
  -> TCP JSONL
  -> dashboard.py listener
  -> aiohttp WebSocket
  -> Vue dashboard + streamStore Web Worker
  -> Three.js typed-array Orbit View + throttled tables
```

The Linux `JoltConsumer` at `temp/bin/linux/<Config>/JoltConsumer` is required
for the intended collision/event runtime. The current dashboard can connect
directly to JSONL for visualization and debugging, but production proximity,
collision, encounter, and docking-scene triggers must come from Jolt collision
output through JoltConsumer or a successor Jolt-backed consumer.

GMAT should be used where its mature mission-analysis model replaces local
custom code: maneuver design and validation, targeting, optimization,
high-fidelity propagation, Monte Carlo, dispersion studies, and external
mission script verification. The GMAT installation remains in the dedicated
Windows worker checkout. WSL uses the authenticated loopback HTTP/JSON bridge
for future prediction and finite burns; it does not import `gmatpy` or launch
`GMAT.exe`/`GmatConsole.exe`. GMAT GUI and independent batch studies are
manual Windows-worker operations only and are not WSL runtime workflows.
NASA TechPort project 17827, "Parallel Enhancements of the General Mission
Analysis Tool", remains the parallelization reference.

Absolute stream time is represented in repo-owned code by optional `time_basis`
metadata whose canonical text field is GMAT `UTCGregorian`
(`epoch_utcgregorian`). Keep high-rate `time` / `t` as relative seconds for
REBOUND, Jolt, rails, interpolation, retained trails, and future-trail points.
GMAT future and maneuver calls derive their script epoch from
`epoch_utcgregorian + current relative t` when metadata is available.

Current rail-mode dynamic overlay path:

```text
CDE2TRK1 rail cache
  -> rails_to_jolt.py samples large rail bodies
  -> web-created dynamic bodies use --dynamic-backend rebound by default
  -> dashboard.py listener
  -> browser worker + Orbit View
```

Rail bodies stay kinematic and authoritative. Browser-created `ship`, `probe`,
and `debris` overlays are the first maneuver-control target because they already
have WebSocket command intake, source-index lookup, runtime-owned state, and a
rail-driven REBOUND backend.

## Event And Collision Policy

Physical contact events must be triggered by Jolt collision output.

Rules:

- REBOUND computes trajectories; it is not the production authority for collision-triggered events.
- Jolt is the authoritative contact/collision detector for event triggering.
- Dashboard event logs should consume Jolt-originated or Jolt-derived event packets.
- Do not infer production collision events from frontend distance checks, orbit crossings, or table state.
- `test_collision.py` collision logs are useful test fixtures, not production event authority.

## Common Commands

Use the official Anaconda Distribution Linux installation and activate the repository's
named environment from the WSL checkout:

```bash
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml  # first setup only
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
npm ci
python scripts/dev.py doctor --profile wsl
```

`environment-wsl.yml` declares the Conda-owned toolchain and dependencies.
`bootstrap-python` then installs vendored REBOUND followed by REBOUNDx in
editable mode; that order is required. Never reuse the legacy Windows
`.conda/`, `node_modules`, or native build tree in WSL.

Development verification:

```bash
python scripts/dev.py check --config Release
python scripts/dev.py test --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

`check` runs Python compilation, strict Vue/TypeScript checks, and portable
build-configuration tests. `test` adds Playwright and runtime suites. `--full`
adds the native Jolt TCP end-to-end test after the Linux binary is built.
`build-frontend` is the explicit operation that refreshes tracked deployable
assets under `static/`; routine checks write only under `temp/test-output/`.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.

PowerShell wrappers are legacy Windows compatibility entry points and are not
the WSL daily workflow. Local GMAT download/check commands likewise belong only
to the Windows GMAT worker checkout.

Optional collision fixture smoke test:

```bash
python test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

Start the local Web Operator (recommended):

```bash
python launcher.py
```

The UI at `http://127.0.0.1:8787` groups Run, Jolt, Ephemeris, GMAT bridge
status, and Components workflows with validated command previews, per-process
status, and bounded logs. GMAT GUI, arbitrary Console, batch, and download
actions remain unavailable in the WSL profile. The direct dashboard path
remains available:

Start dashboard directly:

```bash
python dashboard.py --listen 127.0.0.1:7777 --port 8788
```

Stream REBOUND data:

```bash
python rebound_to_jolt.py --input temp/inputs/many_body_100.bin --mode tcp --host 127.0.0.1 --port 7777 --include-static-source --realtime --dt-out 0.1 --t-end 3600
```

Use GMAT for dynamic-object future trails when the input has physical units and metadata groups:

```bash
python rebound_to_jolt.py --input path/to/dynamic_scene.bin --mode tcp --host 127.0.0.1 --port 7777 --include-static-source --realtime --future-horizon 3600 --future-samples 720 --future-every 60 --future-backend gmat --future-gmat-central-body Earth --future-gmat-groups ship,probe,debris
```

Replay a JSONL file:

```bash
python dashboard.py --replay temp/test-output/collision_100_jolt.jsonl --speed 1 --port 8788
```

Generate test input fixtures:

```bash
python scripts/create_many_body_input.py --output temp/inputs/many_body_100.bin --n-bodies 100 --seed 42
```

Independent GMAT scripts and the GMAT GUI are intentionally not run from WSL.
Run them manually from the dedicated Windows worker checkout using the explicit
`runtime-config\conda-envs\cde2-gmat-worker` prefix; see
`docs/gmat_parallel.md`.

Run the canonical Linux Jolt binary through the cross-platform orchestrator:

```bash
python scripts/dev.py run-jolt --config Release -- --port 7777
```

Use `*_jolt.jsonl` files for dashboard replay, not `*_rebound.jsonl`.

## Architecture

### Backend

| File | Role |
|---|---|
| `launcher.py` | Loopback Web Operator entry point on `127.0.0.1:8787` |
| `cde2_operator/` | Typed config, command construction, process supervision, workflow orchestration, and local API |
| `dashboard.py` | CLI entry point for `--listen`, `--replay`, and `--connect`; computes derived acceleration/orbit fields and broadcasts frames |
| `server.py` | aiohttp HTTP + WebSocket server |
| `data_feed.py` | Packet parsing, JSONL replay, TCP server/client adapters |
| `orbital.py` | Classical orbital element calculation; intentionally has no REBOUND dependency |
| `grouping.py` | Body classification by mass/name |
| `gmat_future.py` | GMAT-backed dynamic-object future trajectory prediction |
| `time_basis.py` | GMAT UTCGregorian parse/normalize/epoch-plus-relative-seconds helpers |
| `rebound_to_jolt.py` | REBOUND to JSONL streamer |
| `rails_to_jolt.py` | CDE2TRK1 rail-cache streamer; default REBOUND backend for web-created dynamic overlays |
| `rebound_binary_stream.py` | Binary protocol streamer for the JoltConsumer runtime path |
| `scripts/download_gmat.py` | Manual Windows-worker GMAT download/validation utility; not a WSL runtime command |
| `scripts/run_gmat_batch.py` | Manual Windows-worker runner for independent GMAT scripts; not exposed by WSL |
| `docs/gmat_parallel.md` | GMAT parallelization policy and TechPort 17827 notes |

### Frontend

The dashboard frontend is a strict TypeScript Vue 3 app built with Vite and
Pinia. Edit source under `frontend/`; use
`python scripts/dev.py check --config Release` for type checking plus an
isolated build without changing `static/`, and use
`python scripts/dev.py build-frontend` only to refresh tracked deployable
assets. High-rate stream parsing and trail caching live in a typed Web Worker
so Vue receives throttled table snapshots and Three receives typed-array render
frames.

| File | Role |
|---|---|
| `frontend/src/main.ts` | Vue and Pinia bootstrap |
| `frontend/src/App.vue` | Responsive composition root, GridStack/tablet layout, store lifecycle, and panel registration |
| `frontend/src/types/dashboard.ts` | Shared protocol, worker-frame, panel, visual, and store-facing contracts |
| `frontend/src/domain/dashboard.ts` | Unit helpers, defaults, and typed `PANEL_MANIFEST` |
| `frontend/src/stores/` | Pinia stream, workspace, runtime-command, and event-feed boundaries |
| `frontend/src/workers/streamStore.worker.ts` | JSON/binary parse, body/trail/future cache, coordinate transforms, typed-array viewer frames |
| `frontend/src/components/ThreeOrbitView.vue` | Persistent Three.js/WebGL Orbit View consuming typed-array frames |
| `frontend/src/styles.css` | Dashboard styling |
| `frontend/operator.html` and `frontend/src/operator/` | Isolated workflow-first local Operator frontend |
| `static/` | Built browser assets served by `server.py` |

Frontend state boundaries:

- `useStreamStore`: WebSocket/worker lifecycle, reconnect, catalog/table/viewer
  frames, snapshots, and the only outbound command transport.
- `useWorkspaceStore`: persisted units, focus/reference, trajectory settings,
  `cde2.panelLayout.v3`, worker configuration, and popout synchronization.
- `useRuntimeStore`: runtime timing/seek, maneuver, create-body, and visual
  command construction; commands are sent through the stream store.
- `useEventsStore`: bounded UI event history.

Current dashboard features to preserve:

- Typed `PANEL_MANIFEST` drives the 12-column desktop GridStack layout and the
  grouped tablet drawer below 1024 px. Adding a panel also requires extending
  the `PanelDefinition` id union and registering the component in `App.vue`.
- Popout viewer synchronization through same-origin `BroadcastChannel`
  snapshots, including focus/reference body, trajectory settings, retained
  history, future trails, units, projection, and camera state.
- Viewer-only `visual` metadata decoupled from collision shape. Geometries:
  sphere, box, cone, cylinder, capsule, disk. Orientation modes: velocity,
  reverse velocity, orbit normal, reverse normal, Euler. `forward_axis`
  (`+x/-x/+y/-y/+z/-z`) exists for online geometry-axis debugging.
- Historical trails in the worker align reference-frame history by timestamp
  and interpolation; do not go back to length-based trail alignment.
- Frontend absolute-time display should format UTCGregorian through explicit
  month tables, not browser `Date.parse`. If `time_basis` is absent, display
  relative `t`.

Read `docs/current_progress.md` for the current handoff before starting
browser-driven maneuver work.

## Vendored Libraries

- `rebound-main/`: REBOUND v4.6.0 source
- `reboundx-main/`: REBOUNDx v4.6.1 source
- `JoltPhysics-master/`: JoltPhysics source, required for JoltConsumer collision/event runtime work
- `third_party/gmat/R2026a/`: ignored NASA GMAT runtime in the dedicated
  Windows worker checkout; it should not be installed in the WSL main checkout

## Key Conventions

- Python comes from the active official Anaconda Distribution environment
  `~/.local/share/anaconda3/envs/cde2-wsl/bin/python`.
- The old checkout-local Windows `.conda/` is legacy only; do not copy or use
  it in WSL.
- `third_party/gmat/` belongs to the dedicated Windows worker checkout. WSL
  reaches it only through the authenticated loopback bridge.
- `temp/inputs/` contains tracked reusable fixtures.
- Generated streams, tests, native builds, caches, GMAT responses, package
  staging, and logs belong under the ignored `temp/` layout in `temp/README.md`.
- `python scripts/dev.py build-jolt` selects Ninja on Linux and normalizes the
  binary to `temp/bin/linux/<Config>/JoltConsumer`.
- No supported ICX or Unreal build entry remains in `cde2_web`.
- This repo is part of a split workspace: `cde2_web` for web/runtime, `cde2_unreal` for Unreal work, and `CDE2_SourceBuild` for source-build staging.
- Do not add Unreal-specific files here.
