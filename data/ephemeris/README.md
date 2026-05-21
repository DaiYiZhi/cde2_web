# Local SPICE Kernels

This directory is the local cache for NASA/JPL NAIF SPICE kernels used to build
CDE2 solar-system inputs and trajectory rails.

The actual kernel files are intentionally ignored by git:

- `de440.bsp` or `de440s.bsp` - planetary SPK ephemeris
- `naif0012.tls` - leap-seconds kernel used for UTC/TDB conversion

Download the default kernels:

```powershell
.\.conda\python.exe scripts\download_spice_kernels.py
```

Convert one epoch into a REBOUND input and optionally bake a CDE2 trajectory
rail cache:

```powershell
.\.conda\python.exe scripts\create_solar_system_from_spice.py `
  --bsp data\ephemeris\de440.bsp `
  --tls data\ephemeris\naif0012.tls `
  --epoch "2026-05-21 00:00:00 UTC" `
  --snapshot-json temp\inputs\solar_system_de440.json `
  --rebound-output temp\inputs\solar_system_de440.bin `
  --rails-output temp\rails\solar_system_de440.trk `
  --duration-days 365 `
  --sample-dt-hours 1
```

Notes:

- The default body list uses planet centers for the inner planets and
  barycenters for the outer giant planets because the generic planetary SPK
  kernels provide those robustly.
- The generated REBOUND input uses `cm`, `cm/s`, `kg`, and
  `G = 6.67430e-5`.
- The generated `CDE2TRK1` rail cache is meant for future C++/Jolt runtime
  sampling, not for Python per-frame gameplay logic.
