# Local SPICE Kernels

This directory is the local cache for NASA/JPL NAIF SPICE kernels used to build
CDE2 solar-system inputs and trajectory rails.

The actual kernel files are intentionally ignored by git:

- `de440.bsp` or `de440s.bsp` - planetary SPK ephemeris
- `naif0012.tls` - leap-seconds kernel used for UTC/TDB conversion
- optional satellite/small-body SPKs such as `mar099s.bsp`, `jup365.bsp`,
  `sat441.bsp`, `plu060.bsp`, and `codes_300ast_20100725.bsp`

Download the default kernels:

```bash
conda activate cde2-wsl
python scripts/download_spice_kernels.py
```

List optional kernels:

```bash
python scripts/download_spice_kernels.py --list
```

Download common optional bodies:

```bash
python scripts/download_spice_kernels.py \
  --kernel de440 \
  --kernel naif0012 \
  --kernel mars_moons \
  --kernel jupiter_moons \
  --kernel saturn_moons \
  --kernel asteroids_300 \
  --kernel pluto_moons
```

Convert one epoch into a REBOUND input and optionally bake a CDE2 trajectory
rail cache:

```bash
python scripts/create_solar_system_from_spice.py \
  --bsp data/ephemeris/de440.bsp \
  --tls data/ephemeris/naif0012.tls \
  --epoch "2026-05-21 00:00:00 UTC" \
  --snapshot-json temp/inputs/solar_system_de440.json \
  --rebound-output temp/inputs/solar_system_de440.bin \
  --rails-output temp/rails/solar_system_de440.trk \
  --duration-days 365 \
  --sample-dt-hours 1
```

Multiple SPK kernels can be loaded by repeating `--bsp`:

```bash
python scripts/create_solar_system_from_spice.py \
  --bsp data/ephemeris/jup365.bsp \
  --bsp data/ephemeris/sat441.bsp \
  --bsp data/ephemeris/codes_300ast_20100725.bsp \
  --bsp data/ephemeris/de440.bsp \
  --tls data/ephemeris/naif0012.tls \
  --rails-output temp/rails/solar_system_de440.trk
```

Notes:

- The default body list uses planet centers for the inner planets and
  barycenters for the outer giant planets because the generic planetary SPK
  kernels provide those robustly.
- The generated REBOUND input uses `cm`, `cm/s`, `kg`, and
  `G = 6.67430e-5`.
- The generated `CDE2TRK1` rail cache can be sampled directly by the C++
  `JoltConsumer` rail mode, avoiding Python per-frame gameplay logic for
  large ephemeris bodies.
- Bodies listed in `body_constants.json` but not covered by the loaded BSP
  files are skipped by default. Add `--strict-bodies` when you want missing
  body coverage to fail the conversion.
- The Jupiter and Saturn major-moon kernels are large. `jup349.bsp` and
  `sat459.bsp` are not the major-moon kernels expected by the default body
  list.
- The converter automatically loads broad `de*.bsp` planetary kernels after
  satellite/small-body kernels because CSPICE gives later-loaded SPKs priority.

Example C++ rail-mode smoke test after building `JoltConsumer`:

```bash
python scripts/dev.py build-jolt --config Release
python scripts/dev.py run-jolt --config Release -- \
  --rails temp/rails/solar_system_de440.trk \
  --duration 3600 \
  --physics-dt 0.0166667 \
  --time-scale 3600 \
  --position-scale 1e-11 \
  --radius-scale 1e-11 \
  --origin-body earth \
  --no-realtime
```

The canonical binary for this command is
`temp/bin/linux/Release/JoltConsumer`. A Windows `JoltConsumer.exe` path is a
legacy Windows-build artifact and must not be selected by the WSL profile.
