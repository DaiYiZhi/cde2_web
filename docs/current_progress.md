# Current CDE2 Web Progress

Last updated: 2026-06-05.

This note summarizes the current dashboard/runtime state for the next work item:
browser-driven maneuver controls.

## Implemented Dashboard Runtime

- `launcher.py` is the main local operator UI for dashboard, streamers,
  JoltConsumer, SPICE import, rail cache selection, GMAT tools, and command
  preview.
- Dashboard layout uses draggable/resizable GridStack panels. The layout is
  persisted in local storage and can be reset from Orbit View.
- Orbit View can pop out into a same-origin viewer window. Main window and
  popout synchronize shared dashboard state through `BroadcastChannel`, including
  focus/reference body, projection, units, trajectory settings, retained history,
  future trails, and camera state.
- WebSocket stream parsing and trajectory/history cache live in
  `frontend/src/workers/streamStore.worker.js`; Three.js receives typed-array
  viewer frames from the worker.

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

## Useful Verification Commands

```powershell
npm run build
.\.conda\python.exe -m py_compile dashboard.py data_feed.py orbital.py gmat_future.py gmat_maneuver.py rebound_to_jolt.py rails_to_jolt.py rebound_binary_stream.py launcher.py future_wire.py runtime_timing.py time_basis.py scripts\create_solar_system_from_spice.py
.\.conda\python.exe scripts\download_gmat.py --check
.\.conda\python.exe test_time_basis.py
.\.conda\python.exe test_binary_protocol.py
.\.conda\python.exe test_runtime_timing.py
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```
