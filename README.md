# cde2_web

cde2_web is the web-facing CDE2 workspace. It contains the browser dashboard, the local REBOUND runtime used to compute trajectories in real time, and the JSONL/binary bridge tools used to stream those trajectories to consumers.

Unreal-specific plugins and bridge code were split out of this repo. Keep Unreal work in `cde2_unreal`; keep dashboard, REBOUND/Jolt streaming, tests, and web visualization work here.

## Current Status

The project has moved beyond a simple REBOUND visualizer. The current working
shape is:

- `launcher.py` starts a loopback-only Web Operator at
  `http://127.0.0.1:8787`. Its workflow-first pages supervise the dashboard,
  streamers, JoltConsumer, SPICE ephemeris tools, and the local GMAT runtime;
  command previews, process status, and bounded logs stay visible in the
  browser UI.
- The dashboard can visualize live JSONL streams, REBOUND-generated streams,
  and baked SPICE rail streams. Orbit View supports body focus, reference-frame
  switching, adjustable trail length, adaptive grid/axis scaling, resizable
  draggable desktop panels, a grouped tablet drawer, and a synchronized pop-out
  viewer window. The Vue application, Pinia stores, and stream Worker are strict
  TypeScript; high-rate parsing and trail caching stay off the main thread.
- Pop-out viewers hydrate through same-origin `BroadcastChannel` snapshots and
  stay synchronized with focus/reference body, trajectory settings, history,
  future trails, units, projection, and camera state.
- The dashboard supports session-local visual appearance metadata for bodies:
  sphere, box, cone, cylinder, capsule, and disk geometry; velocity/orbit-normal
  or Euler orientation; and a `forward_axis` debug control for geometry axes.
- Rail-stream dynamic overlays can now use REBOUND for runtime propagation and
  future trails with `rails_to_jolt.py --dynamic-backend rebound`, while large
  SPICE bodies remain authoritative kinematic rail samples.
- Future-trail traffic has a `future_max_points` cap, bytearray TCP buffering,
  asynchronous rail future workers, and optional binary future packets. JSON
  remains the default future wire format unless explicitly changed.
- Local SPICE import supports multiple BSP kernels, resumable downloads,
  corrupt/incomplete BSP validation, and `CDE2TRK1` rail-cache generation.
- NASA GMAT is now a required local third-party runtime for the maneuver and
  high-fidelity flight-dynamics roadmap. The default project-managed install is
  `third_party/gmat/R2026a`.
- `rebound_to_jolt.py` can use GMAT as the backend for dynamic-object future
  trail prediction while keeping the browser `future_trails` packet shape
  unchanged.
- Absolute stream time uses optional `time_basis` metadata with GMAT
  `UTCGregorian` as the canonical text field (`epoch_utcgregorian`). High-rate
  stream `time` / `t` values remain relative seconds for REBOUND, Jolt, rails,
  interpolation, and future trails.
- Large solar-system bodies are intended to run as pre-baked ephemeris rails:
  runtime samples positions and updates Jolt kinematic bodies or trigger
  volumes.
- Dynamic entities such as spacecraft, probes, debris, and player objects are
  intended to remain runtime-driven by game logic, REBOUND, Jolt, or a custom
  flight-dynamics layer.
- Physical contact events should come from JoltConsumer or a successor
  Jolt-backed runtime, not from frontend distance heuristics.

## What Is Here

```text
cde2_web/
  dashboard.py                  Web dashboard entry point
  launcher.py                   Loopback Web Operator entry point
  cde2_operator/                Typed config, commands, process supervision, and local API
  server.py                     aiohttp static + WebSocket server
  data_feed.py                  JSONL replay/TCP receiver adapter
  orbital.py                    Orbital element calculation for the table
  grouping.py                   Body grouping/classification helpers
  gmat_future.py                GMAT-backed dynamic-object future prediction
  time_basis.py                 GMAT UTCGregorian stream time-basis helpers
  frontend/                     TypeScript Vue 3/Pinia dashboard, stream Worker, and Three.js viewer source
  static/                       Built browser UI assets served by aiohttp
  rebound_to_jolt.py            JSONL REBOUND trajectory streamer
  rails_to_jolt.py              JSONL streamer for baked CDE2TRK1 rail caches
  rebound_binary_stream.py      Binary REBOUND trajectory streamer for JoltConsumer
  scripts/download_gmat.py      Downloads and validates the required NASA GMAT runtime
  scripts/run_gmat_batch.py     Runs multiple GMAT scripts concurrently
  scripts/download_spice_kernels.py
                                Resumable local NAIF/SPICE kernel downloader
  docs/gmat_parallel.md         GMAT parallelization and TechPort 17827 integration notes
  scripts/create_solar_system_from_spice.py
                                Converts local SPICE kernels into snapshots, REBOUND inputs, and rails
  scripts/create_many_body_input.py
                                Generates reusable REBOUND input fixtures
  temp/inputs/many_body_100.bin Tracked 100-body demo input
  rebound-main/                 Vendored REBOUND source tree
  reboundx-main/                Vendored REBOUNDx source tree
  JoltPhysics-master/           Vendored JoltPhysics source tree
  third_party/gmat/             Required local NASA GMAT runtime, ignored by git
  .conda/                       Local Python runtime, ignored by git
```

## Quick Start: Realtime Web Dashboard

### Local Web Operator

Start the local operator:

```powershell
.\.conda\python.exe launcher.py
```

The command binds only to `127.0.0.1:8787` and opens the browser UI. If the
browser does not open automatically, visit:

```text
http://127.0.0.1:8787
```

The Run workflow starts the usual realtime path:

```text
dashboard.py --listen 127.0.0.1:7777 --port 8788
rebound_to_jolt.py --input temp\inputs\many_body_100.bin --mode tcp --host 127.0.0.1 --port 7777 --include-static-source --realtime
```

Operator pages group work by Run, Jolt, Ephemeris, GMAT, and Components rather
than mirroring command-line argument order. They expose individual parameters,
validated command previews, process status and logs, explicit start/stop
actions, and native local file selection. Configuration is normalized and
saved under `temp/operator/config-v1.json`; browser storage is reserved for UI
preferences.

Closing the browser tab does not stop the operator or its child processes. Use
the UI's explicit shutdown action, or press Ctrl+C in the terminal that started
`launcher.py`, to stop managed processes and exit cleanly. The Operator is a
local control surface, not a remotely exposed service.

The Ephemeris workflow can import local SPICE data; the default kernel keys cover `de440`,
`naif0012`, Mars moons, Galilean moons, major Saturn moons, large main-belt
asteroids, and the Pluto system. Some optional kernels are large and may take
time to download. The GMAT workflow installs, validates, and launches the
required local NASA GMAT runtime.

### CLI

Open two PowerShell terminals in this directory.

Terminal 1, start the web dashboard and listen for realtime JSONL:

```powershell
.\.conda\python.exe dashboard.py --listen 127.0.0.1:7777 --port 8788
```

Terminal 2, run REBOUND in realtime and stream to the dashboard:

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime `
  --dt-out 0.1 `
  --t-end 3600
```

Then open:

```text
http://localhost:8788
```

The page should show `connected`, 100 bodies, realtime table updates, acceleration columns, orbital elements, and a rotatable/zoomable 3D Orbit View.

Orbit View notes:

- Right-click a body row to focus the view or set the reference frame to that
  body.
- Right-click a body row and choose `Edit Visual` to change viewer-only geometry,
  dimensions, orientation mode, Euler angles, or local forward axis. These fields
  are visual metadata only and do not change collision shapes.
- Use the Trail slider/number input to control retained trajectory length.
- Drag and resize dashboard panels to adjust the workspace.
- Below 1024 px, use the tablet tool buttons to open grouped data, trajectory,
  control, and event panels without covering Orbit View permanently.
- Use `Popout` to open a dedicated viewer window at `/?viewer=1`; the popout
  receives a retained-history/future snapshot and continues following live
  updates.
- Use `All` to clear focus and fit the full scene again.

## Required NASA GMAT Runtime

GMAT is required for the upcoming browser-driven spacecraft/probe maneuver
workflow and higher-fidelity mission-analysis integration. The runtime binary is
too large to track in git, so the project keeps it under `third_party/gmat/`
locally and provides a repeatable installer.

Download and install the default GMAT release:

```powershell
.\.conda\python.exe scripts\download_gmat.py
```

Validate the local install:

```powershell
.\.conda\python.exe scripts\download_gmat.py --check
```

Expected executables:

```text
third_party/gmat/R2026a/bin/GMAT.exe
third_party/gmat/R2026a/bin/GmatConsole.exe
```

The Operator GMAT workflow exposes the same download/check path plus actions to
start the GMAT GUI, run `GmatConsole.exe` with a selected `.script` file, or
run a parallel GMAT batch.

### Parallel GMAT Batch Runs

NASA TechPort project 17827, "Parallel Enhancements of the General Mission
Analysis Tool", is the project reference for using GMAT as the mature engine
for multicore mission-analysis workloads. The immediate CDE2 implementation is
process-level parallelism over `GmatConsole.exe`, aimed at parameter studies,
Monte Carlo runs, dispersion analysis, launch-window sweeps, and large targeting
case sets.

Run independent scripts concurrently:

```powershell
.\.conda\python.exe scripts\run_gmat_batch.py `
  --script path\to\case_a.script `
  --script path\to\case_b.script `
  --jobs 4 `
  --output-dir temp\gmat-batch
```

Or run a text file containing one GMAT script path per line:

```powershell
.\.conda\python.exe scripts\run_gmat_batch.py `
  --script-list temp\gmat_studies\cases.txt `
  --jobs 8
```

Each job writes a console stdout file, a GMAT log file, and contributes to
`temp/gmat-batch/summary.json`. See `docs/gmat_parallel.md` for the policy on
which CDE2 responsibilities should move to GMAT and which should remain in the
browser/Jolt/SPICE rail runtime.

### GMAT Future-Trail Backend

The browser still receives normal `future_trails` packets. For REBOUND streams,
the prediction backend can now be switched from the native REBOUND-copy
predictor to GMAT:

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input path\to\dynamic_scene.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime `
  --future-horizon 3600 `
  --future-samples 720 `
  --future-every 60 `
  --future-backend gmat `
  --future-gmat-units auto `
  --future-gmat-central-body Earth `
  --future-gmat-groups ship,probe,debris
```

The Operator Run workflow exposes the same streamer controls:
`future-backend`, GMAT units, central body/index, and eligible metadata groups.
`auto` units are read from the REBOUND input metadata JSON generated beside the
`.bin` file. The first GMAT backend predicts selected dynamic bodies relative to
one central body and then maps the result back into the streamed global frame;
large SPICE/rail bodies remain kinematic ephemeris bodies. When a stream has
`time_basis`, GMAT future requests derive the GMAT script epoch as
`epoch_utcgregorian + current relative t`. The streamer and Operator also accept
an optional `--epoch-utcgregorian` override for inputs that do not carry epoch
metadata.

## Generate A New 100-Body Input

```powershell
.\.conda\python.exe scripts\create_many_body_input.py `
  --output temp\inputs\many_body_100.bin `
  --n-bodies 100 `
  --seed 42
```

The generated file is a REBOUND binary/SimulationArchive input. It can be reused by `rebound_to_jolt.py --input`.

## Build Solar-System Inputs From Local SPICE Kernels

Download local NASA/JPL NAIF kernels. Kernel files are stored under
`data/ephemeris/` and ignored by git.

```powershell
.\.conda\python.exe scripts\download_spice_kernels.py
```

Optional SPK kernels can add Mars moons, Galilean moons, major Saturn moons,
Pluto-system moons, and large main-belt asteroids:

```powershell
.\.conda\python.exe scripts\download_spice_kernels.py --list

.\.conda\python.exe scripts\download_spice_kernels.py `
  --kernel de440 `
  --kernel naif0012 `
  --kernel mars_moons `
  --kernel jupiter_moons `
  --kernel saturn_moons `
  --kernel asteroids_300 `
  --kernel pluto_moons
```

Convert `de440.bsp` into a CDE2 snapshot, a REBOUND initial-state input, and an
optional `CDE2TRK1` trajectory rail cache for future Jolt runtime sampling:

```powershell
.\.conda\python.exe scripts\create_solar_system_from_spice.py `
  --epoch "2026-05-21 00:00:00 UTC" `
  --snapshot-json temp\inputs\solar_system_de440.json `
  --rebound-output temp\inputs\solar_system_de440.bin `
  --rails-output temp\rails\solar_system_de440.trk `
  --duration-days 365 `
  --sample-dt-hours 1
```

The converter writes `time_basis.epoch_utcgregorian` into generated snapshot
JSON, the REBOUND sidecar metadata JSON, and `CDE2TRK1` rail headers. Snapshot
rows and rail samples still use relative `t` seconds; the UTCGregorian epoch is
low-frequency metadata for display, GMAT calls, planning, and logs.

Load multiple SPK files by repeating `--bsp`:

```powershell
.\.conda\python.exe scripts\create_solar_system_from_spice.py `
  --bsp data\ephemeris\jup365.bsp `
  --bsp data\ephemeris\sat441.bsp `
  --bsp data\ephemeris\codes_300ast_20100725.bsp `
  --bsp data\ephemeris\de440.bsp `
  --tls data\ephemeris\naif0012.tls `
  --rails-output temp\rails\solar_system_de440.trk
```

Bodies without coverage in the loaded BSP files are skipped by default; pass
`--strict-bodies` when missing coverage should fail the conversion.
`jup365.bsp` and `sat441.bsp` are the kernels used for the default Galilean and
major Saturn moon body definitions; `jup349.bsp`/`sat459.bsp` are not substitutes
for those major moons. The converter automatically loads broad `de*.bsp`
planetary kernels after satellite/small-body kernels, matching CSPICE's
later-loaded-kernel priority.

The REBOUND output can be selected in the local Operator or passed to
`rebound_to_jolt.py --input`. The rail cache can be consumed directly by
`JoltConsumer` so large solar-system bodies run as kinematic ephemeris rails
while dynamic entities are driven by game logic, REBOUND, Jolt, or custom
forces.

Build and smoke-test the C++ rail consumer:

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
```

The wrapper lets CMake select the installed generator and normalizes the
executable to:

```text
temp\build\jolt-consumer\Debug\JoltConsumer.exe
```

Run the consumer against a rail cache:

```powershell
temp\build\jolt-consumer\Debug\JoltConsumer.exe `
  --rails temp\rails\solar_system_de440.trk `
  --duration 3600 `
  --physics-dt 0.0166667 `
  --time-scale 3600 `
  --position-scale 1e-11 `
  --radius-scale 1e-11 `
  --origin-body earth `
  --no-realtime
```

`--physics-dt` is the fixed Jolt step. `--time-scale` controls how many rail
seconds advance per physics second, and `--origin-body` keeps a selected rail
body near local origin for precision.

## Planned Maneuver Controls

The next major feature is browser-driven spacecraft/probe maneuver control.
The intended first milestone is a closed control loop for impulsive maneuvers:

```text
browser Maneuver panel
  -> dashboard command endpoint / WebSocket command
  -> dynamic-entity runtime
  -> velocity/state update
  -> trajectory stream back to dashboard
  -> JoltConsumer collision/event runtime
```

Initial scope:

- Select an existing spacecraft/probe/debris entity from the dashboard.
- Choose a maneuver frame: inertial, selected reference body, or RTN
  radial/tangential/normal frame.
- Apply an immediate impulsive `delta-v`.
- Display current relative state, command vector, and resulting stream updates.
- First backend target should be `rails_to_jolt.py` dynamic overlay bodies:
  they already have WebSocket command intake, source-index lookup, runtime state,
  and the rail-driven REBOUND dynamic backend.
- Large rail/SPICE bodies remain kinematic and should reject committed maneuver
  commands.

Later scope:

- Scheduled burns at a future simulation time.
- Finite-thrust burns with duration, thrust, Isp, and propellant bookkeeping.
- Maneuver preview arcs before execution.
- C++/JoltConsumer integration for authoritative collision/event behavior after
  maneuvers.

Important policy: the dashboard may provide controls and previews, but gameplay
collision/contact outcomes must still come from Jolt or a Jolt-derived runtime.

## Replay A JSONL File Instead

`test_collision.py` can generate JSONL streams compatible with the dashboard:

```powershell
.\.conda\python.exe test_collision.py `
  --scenario two_groups `
  --n 100 `
  --t-end 20 `
  --dt-out 0.05 `
  --output-prefix temp\test-output\collision_100
```

Replay the generated Jolt-format JSONL file:

```powershell
.\.conda\python.exe dashboard.py `
  --replay temp\test-output\collision_100_jolt.jsonl `
  --speed 1 `
  --port 8788
```

Use the `*_jolt.jsonl` file for the dashboard. The `*_rebound.jsonl` file is a lower-level REBOUND record and is not the dashboard protocol.

## Main Protocols

### JSONL: `rebound.jolt.kinematic.v1`

Used by `rebound_to_jolt.py` and the web dashboard.

Frame types:

| Type | Purpose |
|---|---|
| `create_bodies` | Initial body metadata: name, source index, mass, shape radius, optional stream `time_basis` |
| `snapshot` | Per-frame position, velocity, mass, optional acceleration |
| `future_trails` | Optional predicted trajectory polylines for visualization |
| `end` | Stream end marker |

`create_bodies` may include stream-level absolute-time metadata:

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

`epoch_utcgregorian` is the canonical public absolute-time string. Do not make
Unix timestamps or ISO 8601 strings the primary repo-owned interface. If the
epoch is unknown, omit `time_basis`; the dashboard falls back to displaying the
relative stream `t`. Snapshot interpolation, retained history, future trails,
REBOUND integration, Jolt stepping, and binary stream frames continue to use
relative seconds.

Runtime dashboard commands sent back to streamers include:

| Command | Purpose |
|---|---|
| `runtime_timing` | Change runtime time-scale, output FPS, or paused state without changing stream timestamp semantics |
| `runtime_seek` | Step or seek forward in relative stream seconds, then pause at the target time |
| `future_settings` | Change future horizon, samples, refresh cadence, and max total future points |
| `add_body` | Create a dynamic overlay body from the browser |
| `set_visual` | Update session-local viewer appearance metadata without changing collision shape |

`runtime_timing` uses positive `time_scale` values for running speed. A `0x`
request is represented as `paused: true` while retaining the last positive
speed for resume. Snapshot `time` / dashboard `t` values remain relative
seconds; `time_basis.epoch_utcgregorian` remains the canonical absolute epoch
metadata when available.

`runtime_seek` accepts either `delta_seconds` for forward steps or `target_time`
for an absolute relative-seconds target. Browser date input is converted through
`time_basis.epoch_utcgregorian` before sending the command; high-rate packets
still carry only relative `time` / `t` fields.

`visual.orientation.forward_axis` controls which local geometry axis is treated
as the mesh front. It is a viewer/debug field, not a physics attitude model.

### Binary: `rebound.jolt.kinematic.binary.v1`

Used by `rebound_binary_stream.py` and the C++ `JoltConsumer`. The current dashboard can connect directly to JSONL for visualization, but the intended collision/event runtime requires JoltConsumer or a successor Jolt-backed consumer.

## JoltConsumer Runtime Role

JoltConsumer is required for the project's planned encounter and docking architecture. Its job is to receive REBOUND trajectories, create/update Jolt sphere bodies or trigger volumes, and use Jolt collision output to trigger proximity, encounter, collision, and docking-scene events.

Current expectation:

```text
REBOUND trajectory stream
  -> JoltConsumer
  -> Jolt sphere bodies / trigger volumes
  -> collision or proximity event
  -> dashboard event stream
  -> encounter/docking scene
```

JoltConsumer currently has two runtime modes:

- Stream mode: accepts `rebound_binary_stream.py` snapshots over TCP.
- Rail mode: reads `CDE2TRK1` caches directly and samples kinematic bodies at a
  fixed Jolt timestep.

It still needs further development to emit the event stream the dashboard will
consume.

## Event Source Policy

Physical contact events must be triggered by Jolt collision output.

REBOUND provides trajectories and orbital integration. The dashboard may display events, but it should not invent contact events from distance thresholds, orbit crossings, or frontend table state. Production collision/gameplay events should flow from Jolt or a Jolt-derived consumer into the dashboard/event stream.

`test_collision.py` and replay JSONL files may be used as fixtures, but their collision logs are not the production authority.

## Development Checks

Use the local `.conda` interpreter:

```powershell
npm run check
npm run test:frontend
.\scripts\run_tests.ps1 -Config Debug
.\scripts\build_jolt_consumer.ps1 -Config Debug
npm run build
```

npm run check runs strict Vue/TypeScript checking and writes its isolated build
only to temp/test-output/frontend-build/.
npm run test:frontend runs Playwright browser tests and keeps artifacts under
temp/test-output/.
npm run build refreshes the tracked deployable assets under static/.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.

Frontend panels are declared in the typed `PANEL_MANIFEST` in
`frontend/src/domain/dashboard.ts` and registered in `App.vue`'s component map;
that single manifest supplies desktop GridStack layout and tablet grouping.
Components call Pinia actions, while all outbound WebSocket commands pass
through `useStreamStore().sendCommand()`.

Optional local GMAT runtime check:

```powershell
.\.conda\python.exe scripts\download_gmat.py --check
```

Optional collision fixture smoke test:

```powershell
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

For the complete setup, deploy build, native build, test, and source-package
workflow:

```powershell
.\scripts\build_all.ps1 -Config Release -Package
```

The build report is written to `temp/logs/source_build_report.json`; the source
archive is written under `dist/`.

For a compact handoff of the latest dashboard/runtime state, read
`docs/current_progress.md`.

## Git Notes

The root of `cde2_web` is a normal git repository.

Tracked on purpose:

- Dashboard source and static assets
- Bridge/runtime scripts
- REBOUND/Jolt source trees
- `temp/inputs/` reusable input fixtures

Ignored on purpose:

- `.conda/`
- `third_party/gmat/` local NASA GMAT binary install
- `temp/streams/`
- `temp/test-output/`
- `temp/build/`
- `temp/vite-cache/`
- `temp/pycache/`
- `temp/gmat-maneuver/`
- `temp/package-stage/`
- `temp/logs/`
- `dist/` source-package archives

## Split Workspace Notes

- `cde2_web`: web dashboard, realtime REBOUND streamers, reusable physics tests.
- `cde2_unreal`: Unreal-specific plugins, Unreal bridge code, and UE integration work.
- `CDE2_SourceBuild`: source-build workspace kept separate from this repo.
