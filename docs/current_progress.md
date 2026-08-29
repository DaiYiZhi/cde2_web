# Current CDE2 Web Progress

Historical checkpoint: 2026-08-14. Supersession note: 2026-08-25.

> **Historical handoff, not an operating guide.** The current single-entry
> workflow supersedes every setup, build, test, start, and release command in
> this dated record. Use `QUICKSTART_zh-CN.md` for daily work,
> `docs/windows-wsl-install.md` for installation, `docs/build-test.md` for
> build/test, `docs/runtime-protocol.md` for runtime behavior, and
> `docs/source-release.md` for releases. Root-level Python entry points,
> `scripts/dev.py`, tracked `static/`, `temp/`, and other paths named below are
> preserved only as historical evidence; do not use them as current paths.

This note preserves dashboard/runtime state, TypeScript architecture, and
Operator checkpoints as an implementation handoff.

## 2026-08-14 Windows/WSL Hybrid Migration (Historical)

At that checkpoint, the development boundary used the following workstation
paths. The current public tools discover the Windows clone and selected WSL
distribution/user and allocate a per-checkout native state root instead:

```text
Windows Codex/source/Git: D:\Code\cde2_web
Debian WSL source view:   /mnt/d/Code/cde2_web
Linux native state root:  /home/codexdev/.local/state/cde2_web
Linux executor shadow:    /home/codexdev/.local/state/cde2_web/workspace
```

- Windows Codex edited the source, and all Git operations ran from
  `D:\Code\cde2_web` in Windows on that workstation.
- Linux builds, tests, package management, shell scripts, frontend dependencies,
  Jolt binaries, caches, logs, and backend processes run only in Debian WSL.
- At that checkpoint, `scripts/dev.py` synchronized Linux work into a native
  WSL shadow.
- At that checkpoint, `bootstrap-frontend`, `exec`, and `build-frontend`
  managed the frontend and direct shadow commands. In particular,
  `build-frontend` exported generated tracked `static/` assets. Those internal
  command names and that export contract have since been retired; current
  artifacts remain outside the source checkout as specified in
  `docs/build-test.md`.
- Never use Linux `git` against the Windows source view or issue interactive
  Git commands from WSL, and never edit the shadow. The driver may invoke
  Windows `git.exe` through WSL interop for read-only root, revision, and status
  verification. Never mix Windows and Linux `node_modules`, virtual/Conda
  environments, native build trees, or binaries.
- The old `/home/codexdev/projects/CDE2/cde2_web` checkout and OneDrive checkout
  are frozen rollback-only environments. Neither is a development entry point.
- `cde2_wsl` is a Codex project alias for this hybrid workflow, not a
  repository. Do not create `D:\Code\cde2_wsl`.

That migration changed workspace ownership and execution routing, not the
2026-08-11 runtime acceptance conclusions below. The validated Operator,
frontend, REBOUND/SPICE/rail, Jolt collision authority, GMAT bridge, recovery,
and loopback-only networking semantics remain the baseline to preserve.
The 2026-08-14 hybrid route itself was validated with the WSL doctor, `check`,
the full test flow, browser smoke coverage, and the native Jolt validation; the
cold-start, Windows-restart, and `wsl --shutdown` evidence remains the earlier
2026-08-11 runtime acceptance record.

## 2026-08-11 Linux/WSL Cutover Acceptance (Historical)

The technical cutover was accepted on 2026-08-11. At that acceptance point,
the primary Codex project, source checkout, build environment, and Linux
runtime were:

```text
/home/codexdev/projects/CDE2/cde2_web
```

The Windows project-picker path is:

```text
\\wsl.localhost\Debian\home\codexdev\projects\CDE2\cde2_web
```

The project root was verified on the native WSL `ext4` filesystem. This remains
historical acceptance evidence; the 2026-08-14 hybrid boundary above now owns
active source and Git. The former Codex task and checkout under OneDrive are no
longer development entry points.

Acceptance evidence included:

- An independently verified source-only rollback snapshot containing the Git
  bundle, source archive, patches, manifest, and checksums.
- The complete WSL validation flow, strict frontend checks, Playwright
  Chromium tests, bridge protocol/client/server/supervisor tests, Release Jolt
  build, binary streaming, and real Jolt `ContactListener` event tests.
- Two consecutive production frontend builds with no second-build tracked
  `static/` drift.
- Three successful full cold starts.
- Recovery after a real Windows kernel restart and, separately, after an
  explicit `wsl --shutdown`.
- Windows-to-WSL Operator/Dashboard HTTP and WebSocket access with live
  100-body state and future-trail traffic.
- Linux Jolt `cde2.jolt.collision_begin.v1` events from the native
  `ContactListener`, with no Dashboard/Python distance inference.
- Windows GMAT health/version, future prediction, finite burn, token
  protection, clean-worker checks, and same-source-commit validation.
- Clean Operator shutdown with all WSL processes gone and ports
  `7777`/`7778`/`7779`/`8787`/`8788` eventually reusable.
- SHA-256 parity for the copied SPICE kernels, rail cache, and GMAT data.

The 14-day rollback observation period began on 2026-08-11. Keep the frozen
OneDrive checkout intact through at least 2026-08-26; reaching that date does
not authorize automatic deletion or movement. The observation period remains a
rollback safeguard. The 2026-08-14 hybrid migration supersedes only the active
source/Git location described by this historical section.

One accepted networking caveat remains: after Windows has accessed the WSL
Operator, mirrored networking may keep port `8787` reserved for roughly 30
seconds after shutdown even though the process and visible listener are gone.
Use bounded retry/backoff and wait for the port to become bindable; do not use
`0.0.0.0` or launch a duplicate Operator.

## Documentation Authority

| Document | Role |
|---|---|
| `AGENTS.md` | Workspace boundary and contributor policy |
| `README.md`, `README_zh-CN.md` | Project overview and navigation only |
| `QUICKSTART_zh-CN.md` | Unique daily command entry |
| `docs/windows-wsl-install.md` | Unique Windows + WSL2 installation authority |
| `docs/build-test.md` | Build, test, artifact, and validation authority |
| `docs/runtime-protocol.md` | Dashboard, runtime, and protocol authority |
| `docs/source-release.md` | Local deterministic source-release authority |
| `docs/wsl_development.md`, `docs/gmat_parallel.md` | Focused supplemental references |
| `docs/CLAUDE-legacy.md` | Archived Claude compatibility record and current-authority redirect |
| `docs/current_progress.md` | Dated historical acceptance and implementation handoff |
| `docs/superpowers/` dated plans/specs | Archived pre-cutover design records only |

Archived notes may still show the former repository-local Windows `.conda`,
`config-v1.json`, Windows Jolt/frontend runtime, or the old ext4 checkout as the
active Git root. Those commands must not guide a new task. Use the current
Windows clone for editing/Git and root `cde2.ps1` for WSL execution. On this
workstation the accepted clone remains `D:\Code\cde2_web`; public tooling does
not encode that path. Windows-native runtime remains limited to the browser and
dedicated GMAT worker; old WSL and OneDrive checkouts are rollback-only.

## Local Web Operator

- The current Operator implementation lives under `src/cde2/operator/` and
  remains loopback-only at `http://127.0.0.1:8787`. Its public lifecycle entry
  is root `cde2.ps1 start` / `cde2.ps1 stop`, not a root-level Python script.
- The UI is workflow-first: Run coordinates Dashboard and REBOUND/rail
  streamers, while Jolt, Ephemeris, the GMAT bridge, and Components expose
  focused status, validated command previews, and bounded logs.
- Normalized configuration is persisted below the per-checkout WSL state at
  `installed-runtime/operator/config-v3.wsl.json`. Browser storage holds UI
  preferences, not authoritative process commands.
- The Operator is the WSL-local control surface and must stay bound to
  `127.0.0.1`. Bootstrap now advertises the Linux/WSL/POSIX platform,
  action-level capabilities, and independent GMAT bridge service status.
- GMAT being offline never invalidates global `config.canRun`; Dashboard,
  REBOUND, SPICE, rails, and Jolt remain independently runnable.
- Closing the browser tab does not stop the supervisor or child processes.
  Explicit UI shutdown, `cde2.ps1 stop`, and Ctrl+C in the terminal running
  `cde2.ps1 start` are the clean shutdown paths for managed processes.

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
- Windows is the supported source-editing and Git host. Root `cde2.ps1` is the
  sole collaborator-facing runtime/build entry; `tools/build/dev.py` is an
  internal WSL orchestration module, not a second public CLI.
- Editable code is classified under `src/cde2/`, `src/frontend/`, and
  `src/native/jolt_consumer/`; vendored dependencies, tests, fixtures, and
  environment locks live under `third_party/`, `tests/`, `examples/`, and
  `config/environments/` respectively.
- Build products, dependency trees, caches, logs, and mutable state stay outside
  the Windows source checkout. WSL uses its XDG-managed per-checkout state and
  immutable installed runtime; Windows external installation/data defaults to
  `D:\Code\cde2_runtime` and remains configurable. There is no tracked
  `static/` export or `build -UpdateStatic` command.
- Linux JoltConsumer already emits versioned
  `cde2.jolt.collision_begin.v1` packets from its native `ContactListener`.
  Routing those packets into the Dashboard event stream and adding richer
  proximity/encounter semantics are follow-up work; collision authority must
  remain in Jolt.

## Current Verification Pointer

This dated page intentionally no longer carries executable verification
recipes. Run public commands through root `cde2.ps1` as described by
`QUICKSTART_zh-CN.md`. Machine setup is manual and belongs only in
`docs/windows-wsl-install.md`; build/test semantics belong in
`docs/build-test.md`, runtime behavior in `docs/runtime-protocol.md`, and
release rules in `docs/source-release.md`. The old PowerShell wrappers and
direct `scripts/dev.py` examples represent the 2026-08-14 checkpoint only.
