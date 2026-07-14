# Current CDE2 Web Progress

Last updated: 2026-07-14.

This note summarizes the current dashboard/runtime state, including the
TypeScript frontend architecture and local Operator checkpoints, as a handoff
for future work.

## Local Web Operator

- `launcher.py` is now the thin entry point for a loopback-only browser
  Operator at `http://127.0.0.1:8787`; `cde2_operator/` owns typed
  configuration, command construction, process supervision, and the local API.
- The UI is workflow-first: Run coordinates Dashboard and REBOUND/rail
  streamers, while Jolt, Ephemeris, GMAT, and Components expose focused
  process controls, validated command previews, status, and bounded logs.
- Normalized configuration is persisted to
  `temp/operator/config-v1.json`. Browser storage holds UI preferences, not
  authoritative process commands.
- The Operator remains a local control surface and must stay bound to loopback.
  It does not add a remote control plane or change the dashboard, streamer, or
  Jolt protocols.
- Closing the browser tab does not stop the supervisor or child processes.
  Explicit UI shutdown and Ctrl+C in the terminal running `launcher.py` are the
  clean shutdown paths for all managed processes.

## Implemented Dashboard Runtime

- The Operator remains the main local control surface for dashboard, streamers,
  JoltConsumer, SPICE import, rail cache selection, GMAT tools, and command
  preview.
- Desktop layout uses a 12-column draggable/resizable GridStack workspace. The
  `cde2.panelLayout.v3` layout is persisted in local storage and can be reset
  from Orbit View. Below 1024 px, Orbit View stays primary and the remaining
  tools move into a grouped tablet drawer.
- Orbit View can pop out into a same-origin viewer window. Main window and
  popout synchronize shared dashboard state through `BroadcastChannel`, including
  focus/reference body, projection, units, trajectory settings, retained history,
  future trails, and camera state.
- WebSocket stream parsing and trajectory/history cache live in the strict
  TypeScript worker `frontend/src/workers/streamStore.worker.ts`; Three.js
  receives typed-array viewer frames from the worker.
- The checked toolchain pins TypeScript 6.0.3 with `vue-tsc` 3.3.7. TypeScript
  7 currently fails inside that `vue-tsc` release because its internal `tsc`
  package export is no longer available; upgrade the two together after
  `vue-tsc` adds TypeScript 7 support.
- The body table uses fixed-width, no-wrap cells inside its own scroll region.
  Catalog metadata is emitted only when its version changes, so high-rate
  numeric updates do not repeatedly reshape the table or the page.

## Frontend Extension Boundaries

- Shared protocol/UI contracts live in `frontend/src/types/dashboard.ts`;
  constants, unit helpers, and the typed `PANEL_MANIFEST` live in
  `frontend/src/domain/dashboard.ts`.
- Pinia state is split by responsibility: `stream` owns the WebSocket, worker,
  reconnect, snapshots, and outbound transport; `workspace` owns persisted UI,
  layout, trajectory configuration, and popout synchronization; `runtime` owns
  timing, seek, maneuver, and create-body actions; `events` owns the bounded
  event feed.
- Components do not send WebSocket payloads directly. Runtime/workspace actions
  build typed commands and route them through `useStreamStore().sendCommand()`.
- Numeric controls use `frontend/src/components/NumericInput.vue`, which keeps
  transient editing text local and writes only finite numbers to Pinia. Do not
  bind unit-conversion computed setters directly to native number inputs;
  clearing an input would otherwise coerce the empty string to zero.
- To add a panel, add its Vue component, extend the `PanelDefinition` id union,
  add one `PANEL_MANIFEST` entry with desktop layout/minimum size and tablet
  group, then register the component in `App.vue`'s `componentMap`. The same
  manifest drives desktop GridStack and the tablet drawer.

## Trajectory And Future-Trail State

- Both `rebound_to_jolt.py` and `rails_to_jolt.py` accept runtime
  `future_settings` commands: horizon, samples, refresh cadence, and
  `future_max_points`.
- Runtime timing can now be changed while processes are running through
  `runtime_timing` control commands. JSONL streamers, the binary streamer, and
  JoltConsumer rail mode support positive time-scale changes and pause/resume
  without changing relative `time` / `t` stream semantics.
- TCP receive paths use `bytearray` buffering to avoid quadratic large-message
  copies.
- Optional binary future payload support exists through `future_wire.py`,
  `server.py`, `data_feed.py`, and the stream worker. The default wire format is
  still JSON unless explicitly changed with `--future-wire-format`.
- Absolute stream time is now optional `time_basis` metadata carried on
  `create_bodies` / dashboard `init`. The canonical public text field is GMAT
  `UTCGregorian` in `epoch_utcgregorian`; high-rate `time` / `t` remains
  relative seconds for snapshots, interpolation, rails, REBOUND, Jolt, and
  future-trail points.
- GMAT future and maneuver calls derive their script epoch as
  `epoch_utcgregorian + current relative t` when `time_basis` is available.
  The launcher and streamers also support an optional UTCGregorian epoch
  override for inputs or rail caches without epoch metadata.
- SPICE conversion writes `time_basis.epoch_utcgregorian` into generated
  snapshot JSON, REBOUND metadata JSON, and `CDE2TRK1` rail headers. If an epoch
  is unknown, streamers omit `time_basis` and the UI falls back to relative `t`.
- The launcher default `future_max_points` is `24000` to cap payload size.
- Rail mode now supports `--dynamic-backend rebound|rk4|constant`, defaulting to
  `rebound`. In rail mode, large SPICE bodies remain sampled from the `.trk`
  cache while web-created dynamic bodies are integrated by a REBOUND runtime
  driven by rail-body external gravity. `rk4` and `constant` remain fallback
  modes.
- Historical trail rendering aligns reference frames by timestamp/interpolation
  rather than by trail array length. This matters for web-created bodies that
  start later than the rail bodies.

## Visual Appearance System

- Visual appearance metadata is decoupled from collision shape. Dashboard visual
  fields do not affect Jolt collision authority.
- Supported visual geometries: `sphere`, `box`, `cone`, `cylinder`, `capsule`,
  and `disk`.
- Supported orientation modes:
  `velocity`, `velocity_reverse`, `orbit_normal`, `orbit_normal_reverse`, and
  `euler`.
- `orientation.forward_axis` is available for online geometry-axis debugging:
  `+x`, `-x`, `+y`, `-y`, `+z`, `-z`.
- The cone default forward axis is `-z`, so its tip points along `velocity`.
  Other geometries default to `+z`.
- Create Body exposes visual fields. Body rows have a context-menu
  `Edit Visual` modal that sends `set_visual` to the active streamer. Visual
  edits are session-local streamer metadata updates and are not file-persistent.

## Maneuver Work Starting Point

- The intended first maneuver feature is an immediate impulsive `delta-v` command
  for dynamic entities such as `ship`, `probe`, and `debris`.
- Do not implement committed maneuvers as frontend-only offsets. The browser
  should send a WebSocket command to the runtime that owns the dynamic body.
- Large rail/SPICE bodies should remain kinematic and should not accept maneuver
  commands.
- Recommended first backend target: `rails_to_jolt.py` dynamic overlay bodies,
  because they already have a runtime state list, source indices, command intake,
  and REBOUND dynamic backend.
- Keep Jolt collision/event authority unchanged. Maneuvers update dynamic state;
  production contact outcomes must still originate from Jolt/JoltConsumer or a
  Jolt-derived consumer.

## Build Hygiene

- No supported ICX or Unreal build entry remains in `cde2_web`.
- CMake chooses the installed generator instead of naming a machine-specific
  compiler, SDK, or Visual Studio installation.
- Repository scratch paths follow the ignored `temp/` layout documented in
  `temp/README.md`; only `temp/inputs/` is tracked.
- `scripts/run_tests.ps1` and `scripts/build_all.ps1` fail nonzero when native
  commands fail.
- `scripts/run_tests.ps1` recursively compiles `cde2_operator/` and discovers
  root-level `test_operator_*.py` tests when present.

## Useful Verification Commands

```powershell
npm run check
npm run test:frontend
.\scripts\run_tests.ps1 -Config Debug
.\scripts\build_jolt_consumer.ps1 -Config Debug
npm run build
```

npm run check runs strict Vue/TypeScript checking and an isolated Vite build
under temp/test-output/frontend-build/ without changing static/.
npm run test:frontend runs the Playwright browser suite; reports, traces, and
screenshots stay under temp/test-output/.
npm run build refreshes the tracked deployable assets under static/.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.

Optional local GMAT runtime check:

```powershell
.\.conda\python.exe scripts\download_gmat.py --check
```

Optional collision fixture smoke test:

```powershell
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```
