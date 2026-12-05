# CDE2 Web

CDE2 Web is the Windows + WSL2 workspace for the CDE2 browser dashboard and
local orbital/physics runtime. It combines a Vue 3/Three.js dashboard, REBOUND
propagation, a native Jolt collision pipeline, and native maneuver planning
and execution powered by vendored REBOUND IAS15.

## Operating model

- The Windows checkout and Git for Windows are the source authority. WSL owns
  Linux dependencies, native builds, tests, and mutable Linux state.
- Root-level [`cde2.ps1`](cde2.ps1) is the only collaborator-facing Windows
  entry point. Machine provisioning remains an explicit manual process; there
  is no top-level `setup` or `install` command.
- A successful build publishes a content-addressed, immutable runnable version
  outside the checkout. By default, the installation root is the sibling
  `cde2_runtime` directory—for this checkout, `D:\Code\cde2_runtime`.
- `start` runs the installed immutable version, not mutable source files.
  Build products, caches, logs, downloaded runtimes, and secrets do not belong
  in the source tree.
- Frontend production assets are part of the immutable installation. There is
  no tracked `static/` build output and no `build -UpdateStatic` workflow.

## Public workflow

Run the following commands from the repository root in Windows PowerShell:

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 start
.\cde2.ps1 stop
.\cde2.ps1 package
```

| Command | Contract |
|---|---|
| `doctor` | Reports Windows, WSL, Conda, dependency, installation, and port readiness; it remains usable before the project environments exist. |
| `build` | Checks and compiles first-party code, builds Release JoltConsumer and the native maneuver runtime, then installs an immutable runnable version. It does not run tests or modify tracked source. |
| `test` | Requires a current matching build and runs the complete release gate. `test -Quick` is only the shorter edit-loop check. |
| `start` | Starts the installed Operator and a demo in which one REBOUND simulation feeds the Dashboard and Jolt. Waits for the first Jolt update and keeps the foreground session open for cleanup. |
| `stop` | Idempotently stops only processes proven to belong to this checkout/run; unknown port owners are never killed. |
| `package` | From a clean checkout at one exact SemVer tag, rebuilds and tests before creating a deterministic local source release. It does not publish remotely. |

Native maneuvers support impulses, shaped finite burns, orbital reference
frames, future revisions and portable plans. The renderer-independent node
editor API supports later KSP-style orbital handles. See
[native maneuvers](docs/native-maneuvers.md) for the physical Earth-orbit example.

See the [Chinese quick start](QUICKSTART_zh-CN.md) for daily operation and the
[Windows + WSL2 installation guide](docs/windows-wsl-install.md) for machine
and dependency provisioning.

## Repository map

| Path | Ownership |
|---|---|
| `src/cde2/` | First-party Python Dashboard, Operator, streams, runtime helpers, and native maneuvers |
| `src/frontend/` | First-party Vue 3, TypeScript, Pinia, and Three.js frontend |
| `src/native/` | First-party native integration code, including JoltConsumer |
| `third_party/` | Vendored REBOUND, REBOUNDx, and Jolt source; upstream ephemeris authority |
| `tests/` | Unit, integration, contract, native, Windows, and frontend tests |
| `examples/` | Tracked, reusable inputs and replay fixtures |
| `resources/` | Tracked first-party reference data and metadata |
| `config/` | Reproducible environment specifications and exact platform locks |
| `tools/` | Build, WSL, runtime, release, ephemeris, and scenario tooling |
| `temp/` | Ignored, disposable downloads, generated data, logs, and caches |
| `docs/` | Detailed installation, build/test, runtime, release, and architecture documentation |

First-party implementation belongs under `src/`; external components belong
under `third_party/`; verification belongs under `tests/`. Do not reintroduce
first-party modules, tests, generated frontend assets, or native build trees at
the repository root.

## Ephemeris data contract

| Class | Location | Source/release status |
|---|---|---|
| Upstream raw kernels | `third_party/ephemeris/kernels/` | Machine-local, ignored, read-only, and verified against the tracked kernel manifest; never committed or packaged |
| Kernel manifest and upstream attribution | `third_party/ephemeris/` | Tracked source metadata |
| First-party body constants and reference metadata | `resources/ephemeris/` | Tracked source data |
| Downloads, converted JSON/REBOUND outputs, candidate rails, and test caches | `temp/ephemeris/` | Ignored and rebuildable |
| Formally adopted Rail inputs | Logical `data/rails/` (physical `<DataRoot>/rails/`) | Durable user/machine data for streamer/Jolt; never committed or packaged |

In an installed version, logical `temp/ephemeris/` paths map by default to
`<InstallRoot>\temp\ephemeris\`. Persistent user data remains separate under
`<InstallRoot>\data\`. Conversion only creates disposable candidates; the
explicit adopt action validates and atomically promotes a candidate Rail into
`data/rails/` before streamer/Jolt configuration changes.

## Documentation

- [中文 README](README_zh-CN.md)
- [Daily quick start (Chinese)](QUICKSTART_zh-CN.md)
- [Windows + WSL2 manual installation](docs/windows-wsl-install.md)
- [Build and test contract](docs/build-test.md)
- [Runtime and protocol guide](docs/runtime-protocol.md)
- [Orbital mechanics improvement plan (Chinese)](docs/orbital-mechanics-improvement-plan.md)
- [Orbital mechanics P0–P6 completion report (Chinese)](docs/orbital-mechanics-optimization-report.md)
- [Ephemeris raw/metadata/cache contract](third_party/ephemeris/README.md)
- [Local source release guide](docs/source-release.md)
- [Windows/WSL development boundaries](docs/wsl_development.md)
