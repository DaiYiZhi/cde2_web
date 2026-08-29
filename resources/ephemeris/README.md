# CDE2 ephemeris metadata

This directory contains small, tracked, first-party reference metadata only.
`body_constants.json` defines the CDE2 body identifiers, display names, masses,
radii, grouping, parent relationships, and SPICE target names used by the
converter. It does not contain positions, velocities, downloaded kernels, or
generated trajectories.

The three ephemeris data classes are intentionally separate:

- original upstream BSP/TLS inputs and their provenance are documented under
  [`third_party/ephemeris/`](../../third_party/ephemeris/README.md);
- this directory owns the CDE2-maintained body metadata;
- generated snapshots, REBOUND inputs, rails, partial downloads, and test
  scratch use logical `temp/ephemeris/` paths.

The installed runtime maps `temp/ephemeris/...` to
`<InstallRoot>\temp\ephemeris\...`. Direct maintainer tooling maps it to the
checkout's ignored `temp/ephemeris/`. Persistent user data selected with
`-DataRoot` is a separate category and is never an implicit cache target.

Raw kernels and generated caches are not committed or included in source
releases. Only intentionally reviewed, small, stable fixtures may be promoted
to `examples/` or `tests/`.

For the controlled kernel preparation procedure, use the
[Windows + WSL2 installation guide](../../docs/windows-wsl-install.md#7-可选准备-spice-原始星历内核).
