# Source Build Notes

This file records how cde2_web relates to source builds after the workspace split.

It supersedes older source-build notes that assume a Windows full runtime,
repository-local `.conda`, `config-v1.json`, or Windows Jolt executable. Those
instructions are pre-cutover history only.

## Workspace Split

The old combined CDE2 workspace has been split into:

| Workspace | Purpose |
|---|---|
| `cde2_web` | Web dashboard, REBOUND runtime, JSONL/binary streamers, reusable tests |
| `cde2_unreal` | Unreal plugins, Unreal bridge services, UnrealJolt integration |
| `CDE2_SourceBuild` | Separate source-build staging workspace |

cde2_web should not grow new Unreal-specific files. If a change mentions UE, Unreal, Actor components, or UnrealJolt plugins, it belongs in `cde2_unreal`.

## What "Source Build" Means Here

For cde2_web, source build work means:

- building/installing local REBOUND from `rebound-main/`
- optionally building REBOUNDx from `reboundx-main/`
- building the deployable frontend under `static/`
- building JoltConsumer from `JoltPhysics-master/Build` for collision/event runtime work
- validating the JSONL and binary stream protocols
- running the web dashboard against live REBOUND output or `CDE2TRK1` rail
  streams
- optionally packaging the portable source tree under `dist/`

It does not mean building an Unreal host project. No supported ICX or Unreal
build entry remains in this repository; CMake selects the installed generator.

## Minimal Local Build

The sole writable source/Git root is `D:\Code\cde2_web`. Edit and run Git in
Windows only. Start Linux work from its Debian WSL mapping
`/mnt/d/Code/cde2_web`; `scripts/dev.py` synchronizes execution into the native
shadow at `$CDE2_WSL_STATE_ROOT/workspace`, whose default state root is
`/home/codexdev/.local/state/cde2_web`:

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
python scripts/dev.py bootstrap-frontend
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
```

`bootstrap-frontend` installs Linux `node_modules` inside the workspace shadow
and Playwright Chromium under the native state root at
`$CDE2_WSL_STATE_ROOT/playwright`.

Use `python scripts/dev.py build-frontend` only when intentionally refreshing
the tracked deployable frontend under `static/`. See
`docs/wsl_development.md` for the official Anaconda installation and update
workflow.

Windows owns source editing and Git but does not run Linux builds. The separate
Windows GMAT worker runtime mirror keeps its minimal Conda environment under
the explicit sibling `runtime-config` prefix and starts the authenticated
loopback worker:

```powershell
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

Do not run npm, build Jolt, refresh `static/`, or copy a repository `.conda/`
with Windows-native tools. All normal validation runs in Debian WSL through
`scripts/dev.py`; `build-frontend` is the only exception to the Windows
file-editing boundary, performing a controlled export of generated tracked
`static/` output to the Windows source tree. All other source edits remain
Windows operations.

The `check` driver command runs strict Vue/TypeScript checking and writes its
isolated build only to the shadow's `temp/test-output/frontend-build/`. The
`test` driver command writes Playwright reports and artifacts under the
shadow's `temp/test-output/`. `build-frontend` performs the sole controlled
Linux export of generated tracked assets to the Windows source tree's
`static/`.
Python bytecode, `node_modules`, native build trees, test outputs, caches, and
logs remain in the Linux-native state/shadow tree. Do not mix them with Windows
dependencies or native binaries.

For the complete WSL validation flow, run `check`, `build-jolt`, `test --full`,
then `build-frontend` twice and confirm the second build leaves tracked
`static/` unchanged.

## JoltConsumer Runtime

JoltConsumer is required for the collision/event runtime. It receives REBOUND
trajectories, drives Jolt bodies, and emits versioned
`cde2.jolt.collision_begin.v1` packets from its native `ContactListener`.
Dashboard event-stream routing and richer proximity/encounter behavior remain
follow-up work; do not infer production collisions outside Jolt.

The canonical Jolt executable is the Linux artifact produced in the WSL shadow
workspace:

```text
temp/bin/linux/Release/JoltConsumer
```

Then run a binary stream:

```bash
python scripts/dev.py exec -- python rebound_binary_stream.py \
  --input temp/inputs/many_body_100.bin \
  --mode tcp \
  --host 127.0.0.1 \
  --port 7777 \
  --include-static-source \
  --realtime
```

## Web Runtime Smoke Test

Terminal 1:

```bash
python scripts/dev.py exec -- \
  python dashboard.py --listen 127.0.0.1:7777 --port 8788
```

Terminal 2:

```bash
python scripts/dev.py exec -- python rebound_to_jolt.py \
  --input temp/inputs/many_body_100.bin \
  --mode tcp \
  --host 127.0.0.1 \
  --port 7777 \
  --include-static-source \
  --realtime \
  --dt-out 0.1 \
  --t-end 60
```

Open:

```text
http://127.0.0.1:8788
```

Expected:

- WebSocket status is connected
- body count is 100
- table updates continuously
- Orbit View draws 3D trajectories

Current web runtime features include a typed Vue/Pinia frontend, persisted
`cde2.panelLayout.v3` GridStack panels, a grouped tablet drawer, synchronized
popout viewer windows, retained history/future snapshot hydration, session-local
visual geometry metadata, and rail-mode dynamic overlay bodies driven by
`rails_to_jolt.py --dynamic-backend rebound`.

## Files To Avoid In This Repo

Do not add these to cde2_web:

- `UE5Plugin/`
- `UnrealJolt/`
- `rebound_unreal_bridge.py`
- `test_rebound_unreal_bridge*.py`
- Unreal packaging/deployment scripts
- generated Unreal project files

Those belong in `cde2_unreal`.
