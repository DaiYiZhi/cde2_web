# Third-party source, metadata, and upstream inputs

This directory contains upstream source, immutable distribution metadata, and
manifest-verified upstream data inputs used by CDE2. It is intentionally
separate from CDE2 first-party code under `src/` and first-party metadata under
`resources/`.

| Component | Repository content | Version source | License/notice source |
| --- | --- | --- | --- |
| Jolt Physics | Vendored source in `jolt/` | `jolt/Build/CMakeLists.txt` (`5.5.1`) | `jolt/LICENSE` and component notices |
| REBOUND | Vendored source in `rebound/` | `rebound/version.txt` (`4.6.0`) | `rebound/LICENSE` |
| REBOUNDx | Vendored source in `reboundx/` | `reboundx/setup.py` (`4.6.1`) | `reboundx/LICENSE` |
| NASA GMAT | Distribution metadata only in `gmat/` | `gmat/R2026a.manifest.json` | Upstream GMAT distribution and release materials |
| NAIF/JPL ephemeris | Tracked manifest/documentation in `ephemeris/`; ignored local raw files in `ephemeris/kernels/` | `ephemeris/kernels.manifest.json` | Manifest entries and `ephemeris/README.md` |

The CDE2-specific Jolt consumer is first-party integration code and lives in
`src/native/jolt_consumer/`; it is not part of the vendored Jolt tree.

`ephemeris/kernels/` is a narrow exception to the normal no-download rule: it
may contain only complete upstream BSP/TLS or related kernel files that match
the tracked manifest. Those files are machine-local, ignored, treated as
read-only after verification, and excluded from source releases. Partial
downloads and every generated snapshot, REBOUND file, rail, or test result
belong under logical `temp/ephemeris/`, never beside the raw kernels.

Do not place generated build trees, arbitrary downloaded archives, runtime
installations, Conda environments, credentials, tokens, or caches in this
directory. Preserve each upstream component's license, notice, provenance,
expected byte length, and SHA-256 when updating vendored content. CDE2-authored
body constants remain in `resources/ephemeris/body_constants.json`.

The controlled download procedure and its copy-pasteable WSL invocation are
documented only in
[`docs/windows-wsl-install.md`](../docs/windows-wsl-install.md#7-可选准备-spice-原始星历内核).
