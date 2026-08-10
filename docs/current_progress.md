# Current CDE2 Web Progress

Last updated: 2026-08-10.

This note summarizes the current dashboard/runtime state, including the
TypeScript frontend architecture and local Operator checkpoints, as a handoff
for future work.

## WSL Cutover Status

- The original OneDrive checkout is frozen as the rollback environment. A
  source-only Git bundle/archive/patch/manifest snapshot has been independently
  verified, and the WSL and Windows-worker checkouts were created outside
  OneDrive.
- SPICE kernels, the rail cache, and the Windows GMAT tree were copied rather
  than moved and checked with SHA-256.
- Official Anaconda Distribution is installed user-locally in WSL. The named
  Python 3.11 `cde2-wsl` environment passes the WSL doctor. The complete local
  WSL validation driver passes, including strict frontend checks, 21 Playwright
  Chromium tests, bridge protocol/client/server/supervisor tests, the Release
  Jolt build, binary streaming, and the real Jolt contact-event TCP test.
  Two consecutive production frontend builds also produce the same tracked
  `static/` diff. Windows-worker GMAT numerical validation, the live cross-host
  bridge, and restart acceptance checks remain cutover gates; do not treat
  local code completion alone as a production switch.
- The three cold starts, Windows reboot recovery, `wsl --shutdown` recovery,
  and 14-day rollback observation period are operational gates that cannot be
  satisfied by source changes and remain pending until actually performed.

## Documentation Authority

- `AGENTS.md`, the two top-level READMEs, `BUILD_GUIDE.md`,
  `SOURCE_BUILD_README.md`, and `docs/wsl_development.md` describe the active
  cutover model.
- Other tracked guides and dated design plans may still show the former
  repository-local Windows `.conda`, `config-v1.json`, or Windows
  Jolt/frontend runtime. Those commands are legacy records and must not guide a
  new Codex task. The only supported Windows runtime is the dedicated GMAT
  worker; the frozen OneDrive checkout is rollback-only.

## Local Web Operator

- `launcher.py` is now the thin entry point for a loopback-only browser
  Operator at `http://127.0.0.1:8787`; `cde2_operator/` owns typed
  configuration, command construction, process supervision, and the local API.
- The UI is workflow-first: Run coordinates Dashboard and REBOUND/rail
  streamers, while Jolt, Ephemeris, the GMAT bridge, and Components expose
  focused status, validated command previews, and bounded logs.
- Normalized configuration is persisted to
  `temp/operator/config-v2.wsl.json`. Browser storage holds UI preferences, not
  authoritative process commands.
- The Operator is the WSL-local control surface and must stay bound to
  `127.0.0.1`. Bootstrap now advertises the Linux/WSL/POSIX platform,
  action-level capabilities, and independent GMAT bridge service status.
- GMAT being offline never invalidates global `config.canRun`; Dashboard,
  REBOUND, SPICE, rails, and Jolt remain independently runnable.
- Closing the browser tab does not stop the supervisor or child processes.
  Explicit UI shutdown and Ctrl+C in the terminal running `launcher.py` are the
  clean shutdown paths for all managed processes.

## Implemented Dashboard Runtime

- The Operator remains the main WSL control surface for dashboard, streamers,
  Linux JoltConsumer, SPICE import, rail cache selection, bridge health, and
  command preview. Windows GMAT GUI/Console/batch/download actions are not
  advertised by the WSL profile.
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

## Maneuver And GMAT Bridge State

- WSL calls a crash-isolated Windows GMAT worker through authenticated
  HTTP/JSON on `127.0.0.1:8791`. The bridge v1 surface is limited to
  health/version, future prediction, and finite burn.
- The HTTP supervisor never imports `gmatpy`; a single spawned engine child owns
  GMAT and receives serialized jobs through a private multiprocessing pipe.
- Future prediction may fall back to native REBOUND on connection/queue/engine
  availability failures. Authentication and protocol-major errors are
  suppressed after the first failure to avoid a retry storm.
- Finite burn never has a numerical fallback. Calculation is asynchronous so
  the rail stream loop cannot block for the network/GMAT timeout.
- The Windows worker performs pure calculation. The WSL runtime alone decides
  whether an opaque state token is still valid and is the only component that
  can publish `maneuver_commit` or mutate position, velocity, mass, fuel, and
  maneuver generation.
- Large rail/SPICE bodies remain kinematic and cannot accept maneuver commands.
- Jolt remains the sole contact/collision authority; frontend and REBOUND code
  do not synthesize production collision events.

## Build Hygiene

- No supported ICX or Unreal build entry remains in `cde2_web`.
- `scripts/dev.py` is the canonical WSL orchestrator. It uses a fresh Ninja
  build under `temp/build/linux/jolt-consumer/<Config>` and publishes
  `temp/bin/linux/<Config>/JoltConsumer`. Any remaining platform path helpers
  are compatibility implementation details, not a supported Windows
  Jolt/frontend runtime.
- Repository scratch paths follow the ignored `temp/` layout documented in
  `temp/README.md`; only `temp/inputs/` is tracked.
- The supported Windows entry points are the GMAT-worker setup/start scripts.
  Other PowerShell build/test wrappers are pre-cutover compatibility artifacts,
  not a second Windows frontend/Jolt runtime and not the canonical validation
  path.

## Useful Verification Commands

```bash
conda activate cde2-wsl
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

npm run check runs strict Vue/TypeScript checking and an isolated Vite build
under temp/test-output/frontend-build/ without changing static/.
npm run test:frontend runs the Playwright browser suite; reports, traces, and
screenshots stay under temp/test-output/.
npm run build refreshes the tracked deployable assets under static/.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.

The GMAT runtime is validated only in the Windows worker checkout:

```powershell
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

Optional collision fixture smoke test:

```bash
python test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```
