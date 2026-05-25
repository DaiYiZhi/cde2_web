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
- Monte Carlo and dispersion studies
- external mission script verification

Do not move realtime browser rendering, Jolt collision authority, or baked
SPICE rail sampling into GMAT:

- Browser Orbit View remains the visualization/control surface.
- JoltConsumer remains the authority for physical contact/collision events.
- Large solar-system bodies remain SPICE-derived rails in realtime runtime.

## Current Implementation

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
