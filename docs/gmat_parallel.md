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

`gmat_future.py` provides the first GMAT-backed runtime component. It propagates
selected dynamic entities as central-body-relative GMAT spacecraft states, then
`rebound_to_jolt.py` maps those predicted points back into the streamed global
frame and emits the existing `future_trails` JSONL packet.

Enable it on REBOUND streams with:

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input path\to\dynamic_scene.bin `
  --future-backend gmat `
  --future-gmat-central-body Earth `
  --future-gmat-units auto `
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

Example:

```powershell
.\.conda\python.exe scripts\run_gmat_batch.py `
  --script mission_a.script `
  --script mission_b.script `
  --jobs 4 `
  --output-dir temp\gmat-batch
```

Or use a text file containing one script path per line:

```powershell
.\.conda\python.exe scripts\run_gmat_batch.py `
  --script-list temp\gmat_studies\cases.txt `
  --jobs 8
```

Outputs are written under `temp/gmat-batch/` by default:

- per-job console stdout files
- per-job GMAT log files
- `summary.json` with command, elapsed time, and return code for each job

The launcher GMAT tab exposes the same batch runner with a worker-count field.
