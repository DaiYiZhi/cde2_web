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

## 2. Primary WSL Runtime

The primary development and backend environment is the named Conda environment
declared by `environment-wsl.yml`. Install the official Anaconda Distribution
under the WSL user's home directory, then create and validate the environment
from the repository root:

```bash
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
npm ci
npx playwright install chromium
python scripts/dev.py doctor --profile wsl
```

The checkout must live on the native WSL filesystem rather than `/mnt/c`.
Complete setup, update, build, test, and troubleshooting details are in
[`docs/wsl_development.md`](docs/wsl_development.md).

Canonical WSL commands are:

```bash
python scripts/dev.py check --config Release
python scripts/dev.py test --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

## 2.1 Windows GMAT Worker Only

Windows is not a second dashboard/frontend runtime. Its checkout only hosts the
GMAT bridge and a fresh Python 3.11 Conda environment; never copy the old
repository `.conda/` into it:

```powershell
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

The declarative package list is `environment-gmat-worker.yml`; the setup script
uses an explicit conda-forge-only solve and an explicit prefix under
`%USERPROFILE%\Projects\CDE2\runtime-config\conda-envs\cde2-gmat-worker`.
That prefix deliberately bypasses machine-level `envs_dirs` settings, validates
Python 3.11 and bridge imports, then validates the local
`third_party\gmat\R2026a` runtime. It does not install frontend dependencies or
build Jolt on Windows.

## 3. Dashboard Dependencies

The dashboard uses:

- Python `aiohttp`
- TypeScript Vue 3 + Pinia + Vite frontend source under `frontend/`
- Three.js/WebGL for the 3D Orbit View
- Playwright for browser-level frontend tests
- built browser assets under `static/`

Install dependencies if needed:

```bash
npm ci
npx playwright install chromium
```

Use `npm run check` for strict Vue/TypeScript checking plus an isolated frontend
build. Use `npm run test:frontend` for Playwright browser tests. Use
`npm run build` only when refreshing tracked deployable assets under `static/`.
If Playwright reports that Chromium is missing, install it once with
`npx playwright install chromium`.

Run:

```bash
python dashboard.py --listen 127.0.0.1:7777 --port 8788
```

## 4. Realtime Stream Validation

Generate or verify the input fixture:

```bash
python scripts/create_many_body_input.py \
  --output temp/inputs/many_body_100.bin \
  --n-bodies 100
```

Validate that `rebound_to_jolt.py` can produce JSONL:

```bash
python rebound_to_jolt.py \
  --input temp/inputs/many_body_100.bin \
  --mode file \
  --output temp/streams/probe.jsonl \
  --include-static-source \
  --t-end 0.1 \
  --dt-out 0.1
```

Expected result: a JSONL file containing `create_bodies`, two `snapshot` frames, and `end`.
If the input or CLI override provides an epoch, `create_bodies` may include
`time_basis`; the following `snapshot` frames should still use relative seconds.

Validate a rail-cache stream with the current dynamic overlay backend:

```bash
python rails_to_jolt.py \
  --input temp/rails/solar_system_de440.trk \
  --mode file \
  --output temp/streams/rails_probe.jsonl \
  --t-end 3600 \
  --dt-out 600 \
  --future-horizon 3600 \
  --future-samples 64 \
  --future-max-points 24000 \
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

```bash
python scripts/dev.py build-jolt --config Release
```

The WSL Python driver keeps CMake build trees separate from canonical
runtime artifacts:

```text
Linux build tree: temp/build/linux/jolt-consumer/<Config>/
Linux runtime:    temp/bin/linux/<Config>/JoltConsumer
```

Do not add compiler, SDK, Visual Studio installation, or checkout-specific
absolute paths to the build scripts. The Windows checkout is GMAT-worker-only;
building or running a Windows JoltConsumer is not part of the supported
deployment.

## 6. Binary Stream Validation

Write a short binary trajectory file:

```bash
python rebound_binary_stream.py \
  --input temp/inputs/many_body_100.bin \
  --mode file \
  --output temp/streams/trajectory.bin \
  --include-static-source \
  --t-end 1 \
  --dt-out 0.1
```

For TCP validation, start the canonical Linux JoltConsumer in one WSL
terminal:

```bash
python scripts/dev.py run-jolt --config Release -- --port 7777
```

Then run the producer in a second WSL terminal:

```bash
python rebound_binary_stream.py \
  --input temp/inputs/many_body_100.bin \
  --mode tcp \
  --host 127.0.0.1 \
  --port 7777 \
  --include-static-source \
  --realtime
```

## 7. Development Verification

Use the canonical development checks:

```bash
conda activate cde2-wsl
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

npm run check writes its isolated build only to
temp/test-output/frontend-build/.
npm run test:frontend writes reports and artifacts under temp/test-output/.
npm run build refreshes the tracked deployable assets under static/.
Python bytecode, native build trees, test outputs, caches, and logs remain
under temp/.

Optional collision fixture smoke test:

```bash
python test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

`test_collision.py` is a fixture/protocol test. Production physical-contact events must be triggered by Jolt collision output, not REBOUND-only collision callbacks.

REBOUND upstream tests:

```bash
python -m pytest rebound-main/rebound/tests/
```

## 8. Git Hygiene

Ignored:

- `.conda/` (unsupported pre-cutover Windows environment; do not recreate)
- `third_party/gmat/` (present only in the dedicated Windows worker checkout)
- generated scratch directories under `temp/`, except tracked `temp/inputs/`
- `dist/`, `build/`, `out/`, and native binaries

Tracked:

- source files
- docs
- `temp/inputs/` fixtures
- Jolt `Build/` source configuration

Before committing:

```bash
git status --short
git status --ignored --short
```
