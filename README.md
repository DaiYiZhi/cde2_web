# CDE2 Web Runtime

CDE2 combines a browser dashboard with local orbital, ephemeris, maneuver, and
collision runtimes. The supported deployment is now deliberately split:

- WSL2 is the primary source, build, test, and runtime environment. It owns the
  Vue/Vite frontend, Operator, Dashboard, streamers, REBOUND/REBOUNDx, SPICE,
  rail caches, and the Linux `JoltConsumer`.
- Windows hosts only the browser and a dedicated NASA GMAT worker. WSL calls
  that worker through an authenticated HTTP/JSON API on `127.0.0.1:8791`.
- The two operating systems use independent Git checkouts and independent
  native dependency trees. They exchange source only through Git commits.

These instructions supersede pre-cutover notes that use a repository-local
Windows `.conda`, `temp/operator/config-v1.json`, Windows
`JoltConsumer.exe`, or an active OneDrive checkout. Those forms are legacy
rollback/history references, not supported setup instructions.

```mermaid
flowchart LR
    Browser["Windows browser"] -->|"HTTP / WebSocket"| Operator["WSL Operator :8787"]
    Operator --> Dashboard["WSL Dashboard :8788"]
    Operator --> Runtime["WSL REBOUND / SPICE / rails"]
    Runtime -->|"binary TCP"| Jolt["Linux JoltConsumer"]
    Runtime -->|"authenticated HTTP/JSON"| GMAT["Windows GMAT worker :8791"]
```

All listeners remain loopback-only. Do not change a listener to `0.0.0.0` to
work around WSL networking; fix WSL mirrored networking instead.

## Checkout and environment layout

Keep the WSL checkout on the Linux filesystem, for example:

```text
/home/<user>/projects/CDE2/cde2_web
```

Keep the worker checkout under the Windows user profile, not at the root of
`C:\` and not in OneDrive, for example:

```text
%USERPROFILE%\Projects\CDE2\cde2_web-gmat-worker
%USERPROFILE%\Projects\CDE2\runtime-config
```

Never share or copy `.git`, `node_modules`, Conda environments, CMake trees, or
native binaries between the checkouts. Do not run Linux builds from `/mnt/c`.

## WSL quick start

Install the official Anaconda Distribution in the WSL user's home directory,
then create the repository-owned named environment. The base interpreter is
not the project interpreter; `environment-wsl.yml` pins Python 3.11:

```bash
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
npm ci
npx playwright install chromium
python scripts/dev.py doctor --profile wsl
```

If an official Conda build asks for defaults-channel terms before honoring the
YAML `nodefaults` entry, do not accept terms implicitly. The explicit
conda-forge-only fallback is documented in
[`docs/wsl_development.md`](docs/wsl_development.md).

Build and test in WSL with the canonical driver:

```bash
python scripts/dev.py check --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

`check` writes its isolated Vite output under `temp/test-output/`.
`build-frontend` is the only command that refreshes tracked `static/` assets.
The canonical Linux collision runtime is:

```text
temp/bin/linux/Release/JoltConsumer
```

Start the loopback Operator:

```bash
conda activate cde2-wsl
python launcher.py
```

Open `http://127.0.0.1:8787`. Its source-of-truth configuration is
`temp/operator/config-v2.wsl.json`; browser storage contains UI preferences
only. Closing the browser does not stop children—use the explicit shutdown
action or Ctrl+C in the launching terminal.

## Windows GMAT worker

The worker checkout must contain a copied or freshly downloaded
`third_party\gmat\R2026a` tree. Rebuild a minimal named Python 3.11 Conda
environment; never reuse the old repository `.conda` directory:

```powershell
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

The worker validates `GMAT.exe`, `GmatConsole.exe`, the Python 3.11 `gmatpy`
binding, core DLLs, and regenerates the absolute-path
`api_startup_file.txt`. It does not install npm packages, build Jolt, or write
tracked frontend assets.

Bridge v1 exposes only:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/gmat/v1/health` | Supervisor and engine readiness |
| `GET` | `/api/gmat/v1/version` | Protocol, GMAT release, and source commit |
| `POST` | `/api/gmat/v1/future-prediction` | Pure future trajectory calculation |
| `POST` | `/api/gmat/v1/finite-burn` | Pure finite-burn calculation |

Every endpoint requires `X-CDE2-GMAT-Token`. Keep the Windows token under the
user-profile `runtime-config` directory with a current-user ACL, and copy it to
`~/.config/cde2/gmat-bridge.token` in WSL with mode `0600`. The token is never
sent to the browser, placed on a command line, or written to logs.

GMAT GUI, generic Console scripts, batch execution, downloads, and arbitrary
file paths are intentionally not remote bridge capabilities. Run those tools
manually inside the Windows worker checkout when needed.

## Runtime responsibilities

- REBOUND integrates dynamic orbital state and supplies native future fallback.
- SPICE and `CDE2TRK1` rails supply large kinematic ephemeris bodies.
- GMAT performs high-fidelity future and finite-burn calculations; it never
  owns or commits WSL runtime state.
- Jolt is the sole authority for contact/collision events. Dashboard code must
  not synthesize production collisions from distance thresholds.
- A finite-burn result is committed only if its WSL-owned opaque state token is
  still valid. Bridge failure or a stale result must leave position, velocity,
  mass, fuel, and maneuver generation unchanged.

Absolute time is optional low-frequency `time_basis` metadata using GMAT
`UTCGregorian`. High-rate trajectory frames, rails, Jolt, and frontend
interpolation continue to use relative seconds.

## Important paths

| Path | Purpose |
|---|---|
| `launcher.py`, `cde2_operator/` | Loopback Web Operator and process supervision |
| `dashboard.py`, `server.py`, `data_feed.py` | Dashboard HTTP/WebSocket and stream adapters |
| `rebound_to_jolt.py`, `rails_to_jolt.py` | WSL trajectory runtimes |
| `cde2_gmat_bridge/` | Shared bridge protocol, client, server, and crash-isolated supervisor |
| `gmat_future.py`, `gmat_maneuver.py` | Direct GMAT engine functions used only in the worker child |
| `frontend/`, `static/` | Typed Vue source and tracked production assets |
| `JoltPhysics-master/JoltConsumer/` | Authoritative Jolt collision consumer |
| `environment-wsl.yml` | WSL development/runtime Conda environment |
| `environment-gmat-worker.yml` | Minimal Windows worker Conda environment |
| `temp/inputs/` | Tracked reusable inputs |
| `data/ephemeris/`, `temp/rails/` | Local SPICE kernels and rail caches |

## Git and rollback discipline

The WSL checkout is the normal write authority. Keep the worker at an explicit
commit/tag and compare its `/version.source_commit` with the WSL commit. Do not
rsync worktrees or create a cross-OS Git worktree.

The pre-migration Windows/OneDrive checkout is a rollback environment, not an
active source mirror. Do not pull, clean, reset, move, or delete it during the
observation period. A rollback first stops all WSL processes and the Windows
worker, confirms shared ports are free, and then starts the untouched legacy
Operator. Deleting that checkout always requires separate explicit approval.

See [`docs/wsl_development.md`](docs/wsl_development.md),
[`BUILD_GUIDE.md`](BUILD_GUIDE.md), and
[`docs/current_progress.md`](docs/current_progress.md) for setup details and
the current validation status.
