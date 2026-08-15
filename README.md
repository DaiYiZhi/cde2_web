# CDE2 Web Runtime

CDE2 combines a browser dashboard with local orbital, ephemeris, maneuver, and
collision runtimes. The supported deployment uses a deliberate hybrid boundary:

- Windows Codex opens and edits the only writable source/Git root at
  `D:\Code\cde2_web`; all Git operations run there in Windows.
- Debian WSL sees that source at `/mnt/d/Code/cde2_web` and exclusively runs
  Linux builds, tests, package management, shell scripts, the Vue/Vite
  frontend, Operator, Dashboard, streamers, REBOUND/REBOUNDx, SPICE, rail
  caches, and Linux `JoltConsumer`.
- `scripts/dev.py` synchronizes Linux work into an ext4 shadow at
  `$CDE2_WSL_STATE_ROOT/workspace`. The variable defaults to
  `/home/codexdev/.local/state/cde2_web`; Linux `node_modules`, Conda state,
  build trees, caches, logs, and native binaries must never be mixed with
  Windows-native equivalents.
- Windows also hosts the browser and dedicated NASA GMAT worker. WSL calls that
  worker through an authenticated HTTP/JSON API on `127.0.0.1:8791`.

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

## Active Codex project

The hybrid source/runtime routing was implemented and tested on 2026-08-14.
After selecting the new workspace in Codex Desktop, the active Windows project
and the only writable Git checkout must be:

```text
D:\Code\cde2_web
```

A new task should confirm in Windows PowerShell that both the current directory
and `git rev-parse --show-toplevel` resolve there. Debian WSL must use this view
only as its launch point:

```text
/mnt/d/Code/cde2_web
```

The Linux executor copies the source to the native ext4 shadow under
`/home/codexdev/.local/state/cde2_web/workspace`; that shadow is generated
state, not an editable checkout or Git root. `cde2_wsl` is only a Codex project
alias for this workflow, not a repository name, so do not create
`D:\Code\cde2_wsl`.

The runtime inherited the earlier WSL acceptance evidence: three cold starts,
a full Windows restart, and an explicit `wsl --shutdown` recovery. The
2026-08-14 hybrid routing was separately validated with the WSL doctor,
`check`, the full test flow, browser smoke coverage, and native Jolt validation.
The old
`/home/codexdev/projects/CDE2/cde2_web` and OneDrive checkouts remain frozen as
rollback-only during the observation window described in
[`docs/current_progress.md`](docs/current_progress.md), and deleting or moving
either still requires separate approval; neither is an alternate development
tree.

## Checkout and environment layout

Keep exactly one writable source checkout:

```text
Windows source and Git: D:\Code\cde2_web
WSL view of same files: /mnt/d/Code/cde2_web
Linux native state:     /home/codexdev/.local/state/cde2_web
Linux shadow executor:  /home/codexdev/.local/state/cde2_web/workspace
```

Keep the pinned worker runtime mirror under the Windows user profile, not at
the root of `C:\` and not in OneDrive, for example:

```text
%USERPROFILE%\Projects\CDE2\cde2_web-gmat-worker
%USERPROFILE%\Projects\CDE2\runtime-config
```

Never use Linux `git` against the Windows source view or issue interactive Git
commands from WSL, and never edit the shadow workspace. The driver may invoke
Windows `git.exe` through WSL interop for read-only root, revision, and status
verification; user-authored Git operations still belong in Windows PowerShell.
Never place Linux `node_modules`, Conda environments, CMake trees, test output,
or native binaries in the Windows source tree, and never reuse Windows-native
dependency trees in WSL. The driver owns source synchronization into the ext4
shadow.

## WSL quick start

For routine work from Windows PowerShell, use the supported WSL dispatcher:

```powershell
Set-Location D:\Code\cde2_web
.\tools\wsl-run.ps1 -DevArguments @("doctor", "--profile", "wsl")
.\tools\wsl-run.ps1 -DevArguments @("check", "--config", "Release")
.\tools\wsl-run.ps1 -DevArguments @("build-jolt", "--config", "Release")
.\tools\wsl-run.ps1 -DevArguments @("test", "--config", "Release", "--full")
.\tools\wsl-run.ps1 -DevArguments @("exec", "--", "python", "launcher.py")
```

The dispatcher pins Debian/codexdev, activates the Linux Conda environment,
normalizes temporary/cache/proxy settings, and preserves arguments across
`wsl.exe`. The Bash form below is useful when already inside the configured
Debian terminal.

Install the official Anaconda Distribution in the WSL user's home directory,
then create the repository-owned named environment. The base interpreter is
not the project interpreter; `environment-wsl.yml` pins Python 3.11:

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
python scripts/dev.py bootstrap-frontend
python scripts/dev.py doctor --profile wsl
```

`bootstrap-frontend` installs Linux `node_modules` inside the workspace shadow
and Playwright Chromium under the native state root at
`$CDE2_WSL_STATE_ROOT/playwright`.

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

`check` writes its isolated Vite output under the shadow's
`temp/test-output/`.
`build-frontend` is the only exception to the Windows file-editing boundary: it
builds in Linux, then deliberately exports generated tracked `static/` assets
back to the Windows source tree. All other source-file edits remain Windows
operations.
The canonical Linux collision runtime is:

```text
temp/bin/linux/Release/JoltConsumer
```

Start the loopback Operator:

```bash
conda activate cde2-wsl
python scripts/dev.py exec -- python launcher.py
```

Open `http://127.0.0.1:8787`. Its source-of-truth configuration is
`temp/operator/config-v2.wsl.json` inside the Linux shadow; browser storage
contains UI preferences only. Closing the browser does not stop children—use the explicit shutdown
action or Ctrl+C in the launching terminal.

## Windows GMAT worker

The worker runtime mirror must contain a copied or freshly downloaded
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
manually inside the Windows worker runtime mirror when needed.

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
| `$CDE2_WSL_STATE_ROOT/workspace` | Generated ext4 shadow used by Linux commands |

## Git and rollback discipline

`D:\Code\cde2_web` is the sole source-write and Git authority. Make edits and
run user-authored Git commands only from Windows. Linux commands are launched
from `/mnt/d/Code/cde2_web` through `scripts/dev.py`; they must not use Linux
`git` against that view or the ext4 shadow. The driver may call Windows
`git.exe` through WSL interop for read-only root, revision, and status checks.
Keep the GMAT worker runtime mirror at an explicit commit/tag and compare its
`/version.source_commit` with the Windows-source commit. Do not rsync worktrees
or create a cross-OS Git worktree.

The old `/home` checkout and pre-migration OneDrive checkout are rollback
environments, not active source mirrors. Do not pull, clean, reset, move, or
delete either during the observation period. A rollback first stops all WSL
processes and the Windows worker, confirms shared ports are free, and then
starts an approved untouched legacy environment. Deleting either checkout
always requires separate explicit approval.

Use [`docs/wsl_development.md`](docs/wsl_development.md) for WSL setup and
recovery, [`BUILD_GUIDE.md`](BUILD_GUIDE.md) for build/test/runtime validation,
[`GUIDE.md`](GUIDE.md) for dashboard operation, and
[`docs/current_progress.md`](docs/current_progress.md) for the dated acceptance
and implementation status.
