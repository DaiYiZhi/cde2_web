# GMAT Integration and Parallel Batch Studies

> Historical record, retired in September 2026. CDE2 now uses
> [native maneuvers](native-maneuvers.md). The bridge, worker and commands
> described below have been removed from the active runtime and build contract.
> This page is preserved for interpreting old studies, not for installation or operation.

CDE2 uses NASA GMAT R2026a for mission-analysis operations that benefit from a
mature flight-dynamics engine: future trajectory prediction, finite burns,
targeting, optimization, and independent trade-study cases.

This page distinguishes the supported runtime bridge from optional manual
batch execution. Machine installation is defined in
[windows-wsl-install.md](windows-wsl-install.md).

## Architecture boundary

GMAT is a Windows-only external runtime in CDE2:

```text
%LOCALAPPDATA%\CDE2\gmat\R2026a
%LOCALAPPDATA%\CDE2\envs\gmat-worker
%LOCALAPPDATA%\CDE2\workers\<runtime-digest>
```

It is not a Git checkout, vendored binary, WSL package, or part of the CDE2
source ZIP. `third_party/gmat/R2026a.manifest.json` stores only the pinned
distribution identity and integrity metadata.

The selected immutable WSL runtime never imports `gmatpy` and never executes
`GMAT.exe`/`GmatConsole.exe`. Runtime requests cross the authenticated bridge:

```text
WSL runtime
  -> HTTP/JSON + per-user token
  -> 127.0.0.1:8791/api/gmat/v1
  -> immutable Windows GMAT worker
  -> GMAT R2026a Python 3.11 binding
```

The bridge is deliberately narrow: authenticated health/version, future
prediction, and finite-burn operations. Arbitrary GMAT scripts and Console
execution are not bridge or Operator actions.

## NASA parallelization reference

NASA TechPort project 17827, “Parallel Enhancements of the General Mission
Analysis Tool,” is the architectural reference for parallel mission-analysis
workloads:

- [NASA TechPort project 17827](https://techport.nasa.gov/projects/17827)
- [TechPort project API record](https://techport.nasa.gov/api/projects/17827)

Relevant workload classes include parameter sweeps, Monte Carlo/dispersion
analysis, targeting, launch-window analysis, and multiple independent precision
propagations. CDE2's current batch helper provides process-level parallelism
over independent scripts; it is not an internal rewrite of GMAT's engine.

## Runtime future prediction

For the normal installed demo, Operator configuration selects the GMAT bridge
for eligible future trails. `cde2.gmat_bridge.future` owns request formation,
and `cde2.streams.rebound` maps returned central-body-relative points into the
existing streamed `future_trails` shape.

Use GMAT future prediction only when all of the following are known:

- the entity is dynamic (for example `ship`, `probe`, or `debris`);
- position and velocity units are explicit;
- a meaningful central body is selected;
- an epoch is available from stream `time_basis` or an explicit
  `UTCGregorian` override.

Do not replace SPICE rail sampling for large planets/satellites with repeated
GMAT calls. Large ephemeris bodies remain kinematic rails; REBOUND supplies
orbital integration for the live stream; Jolt remains physical contact and
collision authority.

High-rate `time`/`t` remains relative seconds. GMAT calls derive their epoch
from `time_basis.epoch_utcgregorian + current relative t`; they do not change
the public stream into Unix/ISO timestamps.

## Manual process-level batch runner

`tools/gmat/run_gmat_batch.py` runs multiple independent `.script` files with
`GmatConsole.exe`. Run it explicitly in Windows PowerShell with the exact
Windows worker Python, pinned R2026a Console path, explicit external output
directory, and explicit scripts.

The Console path must come from the managed runtime shown below.
`CDE2_GMAT_SOURCE` is only a bootstrap import preference and must never be used
as the batch execution root.

Example:

```powershell
$WorkerPython = Join-Path $env:LOCALAPPDATA "CDE2\envs\gmat-worker\python.exe"
$GmatRoot = Join-Path $env:LOCALAPPDATA "CDE2\gmat\R2026a"
$BatchOutput = "D:\Code\cde2_runtime\data\gmat-batch\trade-study-001"

& $WorkerPython .\tools\gmat\run_gmat_batch.py `
  --gmat-console "$GmatRoot\bin\GmatConsole.exe" `
  --startup-file "$GmatRoot\bin\gmat_startup_file.txt" `
  --script "D:\Mission Studies\mission_a.script" `
  --script "D:\Mission Studies\mission_b.script" `
  --jobs 4 `
  --output-dir $BatchOutput
```

For a text file with one script path per line:

```powershell
& $WorkerPython .\tools\gmat\run_gmat_batch.py `
  --gmat-console "$GmatRoot\bin\GmatConsole.exe" `
  --startup-file "$GmatRoot\bin\gmat_startup_file.txt" `
  --script-list "D:\Mission Studies\cases.txt" `
  --jobs 8 `
  --output-dir "D:\Code\cde2_runtime\data\gmat-batch\dispersion-001"
```

Relative paths inside a script-list file resolve relative to that list file.
Repeated scripts are de-duplicated by resolved path.

Before committing a large study, inspect the exact Console commands without
running them:

```powershell
& $WorkerPython .\tools\gmat\run_gmat_batch.py `
  --gmat-console "$GmatRoot\bin\GmatConsole.exe" `
  --startup-file "$GmatRoot\bin\gmat_startup_file.txt" `
  --script-list "D:\Mission Studies\cases.txt" `
  --jobs 8 `
  --output-dir "D:\Code\cde2_runtime\data\gmat-batch\dry-run" `
  --dry-run
```

Always pass `--gmat-console` and `--output-dir`; this keeps execution independent
of the source checkout and prevents results from being written into Git.

## Batch outputs and failure semantics

The selected output directory contains:

- one captured Console stdout file per job;
- one GMAT log file per job;
- `summary.json` containing resolved command, elapsed time, and return code.

Each script runs in its own `GmatConsole.exe` process. `--jobs` controls the
maximum concurrent process count, not GMAT threads inside one mission. Use
`--timeout <seconds>` for bounded individual jobs when appropriate. A failed or
timed-out case remains visible in the summary and must not be interpreted as a
successful sweep.

Keep mission inputs and study outputs under an external data/project directory.
Do not place them in `%LOCALAPPDATA%\CDE2\workers`, the immutable WSL payload,
or the CDE2 source checkout unless a small, reviewed fixture is intentionally
being added to `examples/` or `tests/`.

## Operational rules

- Run root `doctor` before a study to validate R2026a, worker environment,
  token ACL, and current runtime identity.
- Do not run batch Console operations through the loopback bridge or Operator.
- Do not expose bridge/token data to a mission script, command line, URL, or
  log.
- Do not run GUI/Console jobs from WSL via interop; manual batch jobs are
  Windows-worker operations.
- Do not use an old GMAT checkout, repository-local `.conda`, or machine-global
  worker chosen by `envs_dirs`.
- Batch GMAT results do not become authoritative collision events. Jolt remains
  the only production physical-contact authority.

The bridge and manual batch runner may use the same verified R2026a runtime,
but their lifecycle and API contracts remain separate.
