# Upstream ephemeris inputs

This directory is the local authority for original, externally published
NAIF/SPICE inputs used by CDE2. It deliberately separates immutable upstream
inputs from CDE2 metadata and rebuildable caches:

```text
third_party/ephemeris/
  kernels.manifest.json   tracked provenance, sizes, and SHA-256 values
  kernels/                ignored machine-local BSP/TLS files

resources/ephemeris/
  body_constants.json     tracked first-party CDE2 metadata

temp/ephemeris/
  downloads/              resumable partial downloads
  outputs/                generated snapshots and REBOUND inputs
  rails/                  generated CDE2TRK1 caches
  tests/                  disposable diagnostics
```

For direct source-maintainer commands, the physical cache is the checkout's
ignored `temp/ephemeris/`. An installed runtime instead maps the same logical
paths to `<InstallRoot>\temp\ephemeris\` by default, or
`<TempRoot>\ephemeris\` when explicitly configured. `DataRoot` is never an
automatic cache target.

`kernels/` is ignored because the complete local set is over 2 GiB and is
distributed by its upstream authority. Raw kernels are not build artifacts and
must not be edited. They also do not enter ordinary Git history or CDE2 source
ZIPs. The tracked manifest is the reviewable source of download URL, expected
size, SHA-256, kernel type, and selection role.

The downloader writes `.part` files only below `temp/ephemeris/downloads`,
validates completed content, and then promotes it into `kernels/`. Every
downloadable manifest entry has a pinned size and SHA-256 and must match both
values. `de440s` is a pinned optional compatibility kernel; it is not part of
the default kernel selection.

`kernels/legacy/` contains locally retained upstream inputs that are not used
by the default body selection. In particular, `jup349.bsp` and `sat459.bsp`
must not be substituted for the recommended `jup365.bsp` and `sat441.bsp`.
Their local bytes are recorded, but their original download URLs have not been
re-established and are intentionally left null.

SPICE software and data remain governed by the terms and notices published by
NASA NAIF/JPL. Keeping a local verified copy does not change upstream
ownership or grant CDE2 permission to redistribute the multi-gigabyte files.

Use the single controlled procedure in the
[Windows + WSL2 installation guide](../../docs/windows-wsl-install.md#7-可选准备-spice-原始星历内核)
to list, download, resume, and verify kernels. Do not create a second download
recipe beside that authority.
