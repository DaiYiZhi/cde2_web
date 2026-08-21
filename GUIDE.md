# cde2_web Usage Guide

This guide explains how to use the cde2_web dashboard, realtime REBOUND stream, JSONL replay mode, and test input generator.

Open and edit the sole source/Git root at `D:\Code\cde2_web` in Windows, and
run Git only there. Use Debian WSL at `/mnt/d/Code/cde2_web` for Linux builds,
tests, package management, shell scripts, and runtime processes with the
official Anaconda Distribution named environment `cde2-wsl`.
`scripts/dev.py` synchronizes execution to
`$CDE2_WSL_STATE_ROOT/workspace` (default state root
`/home/codexdev/.local/state/cde2_web`). Never mix Windows and Linux
`node_modules`, virtual/Conda environments, build trees, or native binaries.

## 1. Runtime Model

cde2_web uses this realtime path:

```text
REBOUND input file
  -> rebound_to_jolt.py realtime integration
  -> TCP JSONL stream
  -> dashboard.py listener
  -> browser WebSocket
  -> table + 3D Orbit View + energy/event panels
```

The browser does not run the N-body simulation. Realtime physics is computed by `rebound_to_jolt.py`; the dashboard receives and displays the latest frames.

The dashboard can also use baked SPICE rail caches:

```text
CDE2TRK1 rail cache
  -> rails_to_jolt.py samples rail bodies
  -> web-created dynamic overlay bodies use REBOUND/rk4/constant backend
  -> TCP JSONL stream
  -> dashboard.py listener
  -> browser WebSocket
```

In rail mode, large solar-system bodies stay authoritative rail samples. Dynamic
objects created from the browser are separate overlay entities and default to
`--dynamic-backend rebound`.

For the intended encounter/docking architecture, the Linux JoltConsumer at
`temp/bin/linux/<Config>/JoltConsumer` is required:

```text
REBOUND trajectory stream
  -> JoltConsumer
  -> Jolt sphere bodies / trigger volumes
  -> collision or proximity event
  -> dashboard event stream
  -> encounter/docking scene
```

The direct JSONL dashboard path is still useful for visualization and debugging, but production contact/proximity events must come from Jolt collision output.

### 1.1 Absolute Time Model

Simulation time on the high-rate path is still relative seconds. `snapshot`
frames, future trails, retained trail history, REBOUND integration, rail
sampling, and Jolt stepping should continue to use `time` / `t`.

Absolute time is optional stream metadata. When known, streamers attach
`time_basis` to the initial `create_bodies` packet and the dashboard forwards it
through `init`:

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

`epoch_utcgregorian` is the canonical absolute-time text field for repo-owned
interfaces. GMAT future and maneuver calls derive their epoch as
`epoch_utcgregorian + current relative t`. If `time_basis` is absent, the UI
shows relative `t` only. Frontend UTCGregorian parsing uses explicit month
tables, not browser `Date.parse`.

## 2. Start The Realtime Dashboard

### 2.1 Local Web Operator

The recommended local entry point is the workflow-first Web Operator:

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda activate cde2-wsl
python scripts/dev.py doctor --profile wsl
python scripts/dev.py exec -- python launcher.py
```

It binds only to `http://127.0.0.1:8787`. The WSL launcher intentionally does
not start the Windows browser; open that address manually. The Run page
coordinates Dashboard and REBOUND/rail streamer workflows; Jolt, Ephemeris,
and Components expose WSL processes, while the GMAT page reports the Windows
worker bridge capability and health. GMAT GUI, arbitrary Console, batch, and
download actions are unavailable in the WSL profile. This control surface
remains local and does not change the runtime protocols or Jolt's
collision/event authority.

Normalized WSL configuration is stored in the native shadow at
`temp/operator/config-v2.wsl.json`. A retained `config-v1.json`, if present,
is legacy Windows input for one-way migration and is not the WSL source of
truth.
Closing the browser tab leaves the supervisor and managed processes running.
Use the explicit shutdown action in the UI, or press Ctrl+C in the launching
terminal, when the operator and all of its managed processes should stop.

The following sections show the equivalent direct CLI path.

### 2.2 Start Dashboard

```bash
cd /mnt/d/Code/cde2_web
conda activate cde2-wsl
python scripts/dev.py exec -- \
  python dashboard.py --listen 127.0.0.1:7777 --port 8788
```

| Option | Meaning |
|---|---|
| `--listen 127.0.0.1:7777` | Dashboard listens for an incoming CDE2 JSONL TCP stream |
| `--port 8788` | Browser HTTP/WebSocket port |

### 2.3 Start REBOUND Realtime Integration

```bash
cd /mnt/d/Code/cde2_web
conda activate cde2-wsl
python scripts/dev.py exec -- python rebound_to_jolt.py \
  --input temp/inputs/many_body_100.bin \
  --mode tcp \
  --host 127.0.0.1 \
  --port 7777 \
  --include-static-source \
  --realtime \
  --dt-out 0.1 \
  --t-end 3600
```

| Option | Meaning |
|---|---|
| `--input` | REBOUND SimulationArchive/bin input file |
| `--mode tcp` | Send JSONL frames over TCP |
| `--host` / `--port` | Dashboard data listener address |
| `--include-static-source` | Include the central massive body in the stream |
| `--realtime` | Sleep to match wall-clock pacing |
| `--dt-out` | Output frame interval |
| `--t-end` | Simulation end time |
| `--epoch-utcgregorian` | Optional GMAT UTCGregorian epoch override when the input metadata has no epoch |

### 2.4 Open Browser

```text
http://127.0.0.1:8788
```

Expected state:

- top status shows `connected`
- body count appears in `sim-info`
- table updates position, velocity, acceleration, non-gravity acceleration, and orbital elements
- Orbit View supports drag-to-rotate and wheel-to-zoom

### 2.5 Rail Cache Streamer

For generated SPICE rail caches:

```bash
python scripts/dev.py exec -- python rails_to_jolt.py \
  --input temp/rails/solar_system_de440.trk \
  --mode tcp \
  --host 127.0.0.1 \
  --port 7777 \
  --realtime \
  --dt-out 120 \
  --future-horizon 15552000 \
  --future-samples 720 \
  --future-max-points 24000 \
  --dynamic-backend rebound
```

`--dynamic-backend rebound` keeps rail bodies kinematic but integrates
web-created dynamic bodies with REBOUND under rail-body gravity. `rk4` and
`constant` are available for comparison or fallback.
Rail headers generated by the SPICE converter can carry the same `time_basis`
metadata; the streamer forwards it only on initialization packets.

## 3. Generate Test Inputs

The repo includes this default 100-body input:

```text
temp/inputs/many_body_100.bin
```

Regenerate it:

```bash
python scripts/dev.py exec -- python scripts/create_many_body_input.py \
  --output temp/inputs/many_body_100.bin \
  --n-bodies 100 \
  --seed 42 \
  --disk-inner 0.55 \
  --disk-outer 4.2
```

Common options:

| Option | Default | Meaning |
|---|---:|---|
| `--n-bodies` | `100` | Total body count, including the central star |
| `--seed` | `42` | Deterministic random seed |
| `--disk-inner` | `0.55` | Inner disk boundary |
| `--disk-outer` | `4.2` | Outer disk boundary |
| `--star-mass` | `1.0` | Central star mass |
| `--integrator` | `ias15` | Integrator stored in the input file |

## 4. JSONL Replay Mode

Replay an existing dashboard-compatible JSONL file:

```bash
python scripts/dev.py exec -- python dashboard.py \
  --replay test_data.jsonl \
  --speed 1 \
  --port 8788
```

Generate a compatible collision test stream:

```bash
python scripts/dev.py exec -- python test_collision.py \
  --scenario two_groups \
  --n 40 \
  --t-end 10 \
  --dt-out 0.1 \
  --output-prefix temp/test-output/collision_40
```

Replay it:

```bash
python scripts/dev.py exec -- python dashboard.py \
  --replay temp/test-output/collision_40_jolt.jsonl \
  --speed 1 \
  --port 8788
```

Use `*_jolt.jsonl` for the dashboard. `*_rebound.jsonl` is a lower-level REBOUND record and is not the dashboard protocol.

Collision packets generated by `test_collision.py` are replay/test fixtures. Production physical-contact events must come from Jolt collision output.

## 5. Dashboard Data Fields

The dashboard converts CDE2 JSONL packets into browser state frames.

### Stream Metadata

From `create_bodies` / dashboard `init`:

| Field | Meaning |
|---|---|
| `time_basis` | Optional stream epoch metadata. Canonical absolute text is GMAT `UTCGregorian` in `epoch_utcgregorian`; per-frame `t` remains relative seconds. |

### Body Metadata

From `create_bodies`:

| Field | Meaning |
|---|---|
| `id` | body name |
| `idx` | REBOUND/source index |
| `m` | mass |
| `r` | radius |
| `group` | dashboard display group |

### State Frame

From `snapshot`, with dashboard-derived fields:

| Field | Meaning |
|---|---|
| `x y z` | position |
| `vx vy vz` | velocity |
| `ax ay az` | total acceleration; estimated from velocity deltas if missing |
| `gax gay gaz` | dashboard-estimated gravity acceleration |
| `ngax ngay ngaz` | non-gravity acceleration, `a - gravity` |
| `orbit` | orbital elements relative to primary index 0 |

## 6. Event Source Policy

Physical contact events must be triggered by Jolt collision output. REBOUND provides orbital integration and trajectory data; it is not the production authority for collision-triggered events.

The dashboard may display incoming collision/event packets, but it should not infer production collision events from distance thresholds, frontend table state, or orbit crossing checks.

## 7. Orbit View Controls

Orbit View is a frontend canvas 3D orthographic projection.

| Action | Effect |
|---|---|
| mouse drag | rotate camera |
| mouse wheel | zoom |
| `XY` | top-down preset |
| `XZ` | X-Z preset |
| `YZ` | Y-Z preset |
| `Popout` | open a synchronized viewer-only window |

The frontend stores recent trails in memory. The default trail length is 300 frames per body.

Popout windows use same-origin `BroadcastChannel` snapshots. They inherit the
current focus/reference body, camera, units, trajectory settings, retained
history, and future predictions, then keep their own live WebSocket connection.

Desktop widths use the persisted 12-column `cde2.panelLayout.v3` GridStack
layout. Below 1024 px, Orbit View remains visible and the other panels are
grouped into Data, Trajectory, Control, and Events tabs in a tablet drawer.

## 8. Visual Appearance Controls

Viewer visual metadata is separate from collision shape. Changing visual
geometry does not change Jolt collision/event authority.

Create Body and the body-row context menu `Edit Visual` support:

| Field | Meaning |
|---|---|
| `geometry` | sphere, box, cone, cylinder, capsule, or disk |
| dimensions | geometry-specific display dimensions |
| `orientation.mode` | velocity, reverse velocity, orbit normal, reverse normal, or Euler |
| `orientation.forward_axis` | local geometry axis used as "front": `+x`, `-x`, `+y`, `-y`, `+z`, `-z` |
| yaw/pitch/roll | Euler angles in degrees |

The cone default forward axis is `-z`, so the tip points along velocity. Use the
Axis dropdown to debug any geometry that appears rotated or reversed.

## 9. Development Build and Checks

From `/mnt/d/Code/cde2_web` in Debian WSL, activate `cde2-wsl`, then use the
hybrid orchestrator. It synchronizes each Linux operation to the ext4 shadow:

```bash
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py test --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

- `check` compiles first-party Python, runs strict Vue/TypeScript checking and
  an isolated Vite build without changing `static/`.
- `test` adds Playwright, runtime, Operator, and bridge tests; reports and
  artifacts stay under the shadow workspace's `temp/test-output/`.
- `build-jolt` uses the Linux CMake/Ninja tree under
  shadow path `temp/build/linux/jolt-consumer/<Config>/` and publishes
  `temp/bin/linux/<Config>/JoltConsumer` there.
- `build-frontend` is the only exception to the Windows file-editing boundary:
  it builds in Linux and deliberately exports generated tracked assets to the
  Windows source tree's `static/`. All other source edits remain Windows
  operations.

The PowerShell build/test wrappers are supported thin frontends to
`tools/wsl-run.ps1`; they do not implement a Windows-native build. Windows
`JoltConsumer.exe` paths remain legacy history and are not the WSL workflow.

Frontend extension points are typed. Add a new panel component, extend the
`PanelDefinition` id union in `frontend/src/types/dashboard.ts`, add one entry
to `PANEL_MANIFEST` in `frontend/src/domain/dashboard.ts`, and register the
component in `App.vue`'s `componentMap`. The manifest's layout and group fields
drive both GridStack and the tablet drawer. Components should call Pinia store
actions; only the stream store owns WebSocket command transport.

## 10. Troubleshooting

### Operator Does Not Open

Open `http://127.0.0.1:8787` directly and confirm the terminal running
`launcher.py` is still active. Port 8787 is the local Operator; the dashboard
it supervises normally remains on port 8788.

### Browser Shows `disconnected`

Check that Dashboard is running:

```bash
ss -ltn | grep ':8788 '
```

### Browser Is Connected But Has No Data

Check whether the REBOUND stream is connected to the dashboard data port:

```bash
ss -ltn | grep ':7777 '
```

### `import rebound` Fails

Confirm the official Anaconda Distribution named environment and interpreter:

```bash
conda activate cde2-wsl
python scripts/dev.py exec -- \
  python -c "import sys, rebound; print(sys.executable, rebound.__version__)"
```

If that fails, reinstall local REBOUND:

```bash
conda env update --name cde2-wsl --file environment-wsl.yml --prune
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
```

### Codex or VS Code Workspace Uses Old Paths

Open the Windows source root directly in Codex:

```text
D:\Code\cde2_web
```

The accepted Codex project must report `D:\Code\cde2_web` as both its Windows
current directory and Git root. Debian WSL uses `/mnt/d/Code/cde2_web` only as
the launch point; `$CDE2_WSL_STATE_ROOT/workspace` is generated state and must
not be opened as a source project. The old `/home` and OneDrive checkouts remain
frozen. `cde2_wsl` is a Codex project alias, not a second repository; do not
create `D:\Code\cde2_wsl`.
