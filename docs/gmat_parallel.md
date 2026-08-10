# GMAT Parallel Integration

This project treats NASA GMAT as the preferred mission-analysis engine for
spacecraft/probe maneuver design, high-fidelity propagation, targeting,
optimization, and batch trade studies.

## NASA TechPort 17827

NASA TechPort project 17827, "Parallel Enhancements of the General Mission
Analysis Tool", is the architecture reference for this direction:

```text
https://techport.nasa.gov/projects/17827
https://techport.nasa.gov/api/projects/17827
```

The project describes GMAT as open-source mission-design software whose original
architecture was intended to support multiple parallel space-flight problem
runs. It specifically calls out workload classes that benefit from parallel
execution:

- parametric studies
- Monte Carlo analysis
- large-scale targeting problems
- dispersion analysis
- launch-window analysis
- simultaneous precision propagation for collision-avoidance studies

## CDE2 Policy

WSL is the source/build/runtime authority. NASA GMAT remains installed only in
the dedicated Windows worker checkout. Runtime future prediction and finite
burns cross the authenticated loopback bridge at `127.0.0.1:8791`; WSL does
not import `gmatpy`, execute `GMAT.exe`, or launch `GmatConsole.exe`.

Use GMAT where its mature mission-analysis model is the better wheel:

- maneuver design and validation
- targeting and optimization
- high-fidelity propagation for spacecraft/probes
- future trajectory prediction for dynamic spacecraft/probe/debris entities
- Monte Carlo and dispersion studies
- external mission script verification

Do not move realtime browser rendering, Jolt collision authority, or baked
SPICE rail sampling into GMAT:

- Browser Orbit View remains the visualization/control surface.
- JoltConsumer remains the authority for physical contact/collision events.
- Large solar-system bodies remain SPICE-derived rails in realtime runtime.

## Current Implementation

### Runtime Future Trails

`gmat_future.py` defines the existing prediction behavior, while the WSL
runtime reaches the Windows native engine through the authenticated GMAT
bridge. Selected dynamic entities are sent as central-body-relative numerical
states; `rebound_to_jolt.py` maps returned points into the streamed global
frame and preserves the existing `future_trails` packet.

Enable it on REBOUND streams with:

```bash
conda activate cde2-wsl
python rebound_to_jolt.py \
  --input path/to/dynamic_scene.bin \
  --future-backend gmat \
  --future-gmat-central-body Earth \
  --future-gmat-units auto \
  --future-gmat-groups ship,probe,debris
```

The first implementation is intentionally scoped to dynamic entities with known
physical units and one selected central body. It does not replace SPICE rail
sampling for large solar-system bodies, and it does not change Jolt's authority
for contact/collision events.

GMAT epochs should come from stream `time_basis` when available. Repo-owned
absolute-time metadata uses GMAT `UTCGregorian` in `epoch_utcgregorian`, while
the stream's high-rate `time` / `t` values stay relative seconds. Future-trail
and maneuver calls should pass GMAT the derived epoch
`epoch_utcgregorian + current relative t`; the launcher/streamers may provide an
explicit `--epoch-utcgregorian` override when input or rail metadata has no
epoch.

### Batch Script Parallelism

`scripts/run_gmat_batch.py` provides process-level parallelism over
`GmatConsole.exe`. This is not an internal GMAT engine rewrite. It runs many
independent GMAT scripts concurrently, which matches the embarrassingly parallel
classes listed above and gives the project an immediate multicore path.

This batch runner, `GMAT.exe` GUI use, arbitrary Console execution, downloads,
and general mission scripts are **manual Windows-worker operations only**. They
are not exposed by the WSL Operator, are not part of the WSL runtime, and must
not be added to the loopback calculation bridge. Start them explicitly from
the dedicated Windows worker checkout using its separate Conda environment
under `runtime-config\conda-envs\cde2-gmat-worker`. The environment may be
managed by the official Anaconda Distribution; it must never be copied from the
legacy checkout-local `.conda` directory or resolved through a machine-level
`envs_dirs` entry.

Example:

```powershell
$WorkerEnv = Join-Path $env:USERPROFILE "Projects\CDE2\runtime-config\conda-envs\cde2-gmat-worker"
conda run --prefix $WorkerEnv python scripts\run_gmat_batch.py `
  --script mission_a.script `
  --script mission_b.script `
  --jobs 4 `
  --output-dir temp\gmat-batch
```

Or use a text file containing one script path per line:

```powershell
$WorkerEnv = Join-Path $env:USERPROFILE "Projects\CDE2\runtime-config\conda-envs\cde2-gmat-worker"
conda run --prefix $WorkerEnv python scripts\run_gmat_batch.py `
  --script-list temp\gmat_studies\cases.txt `
  --jobs 8
```

Outputs are written under `temp/gmat-batch/` by default:

- per-job console stdout files
- per-job GMAT log files
- `summary.json` with command, elapsed time, and return code for each job

Any documentation or old Operator configuration that launches these commands
from the main checkout is legacy Windows behavior, not the current WSL/worker
architecture.
