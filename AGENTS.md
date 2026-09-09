# AGENTS.md — cde2_web workspace

`cde2_web` contains the CDE2 browser dashboard, local simulation runtime,
native Jolt consumer, and their build/release tooling. The repository root is a
normal Git checkout.

## Source and Git authority

On this workstation, the only writable source/Git root is
`D:\Code\cde2_web`. Open, edit, and run Git from Windows at that path. This is
a workstation fact, not a public path requirement: `cde2.ps1` supports a clone
on any local Windows drive and in paths containing spaces or Unicode.

Before development, verify in Windows PowerShell that both the current
directory and `git rev-parse --show-toplevel` resolve to the intended Windows
checkout. Do not use Linux Git against the Windows mount or the WSL shadow, and
do not edit files in the shadow. The runner may call Windows `git.exe` through
WSL interop only for read-only identity, status, and tracked-file discovery.
Old `/home/...` and OneDrive checkouts are frozen rollback copies, not alternate
workspaces.

Windows owns source editing, Git, browser launch, and the runtime launcher. The selected WSL2 distribution owns Linux Python/Node/CMake/Ninja,
dependency installation, native compilation, tests, and runtime processes.

Do not run project Python, `pip`, `npm`, `npx`, CMake, native binaries, or test
suites directly with a Windows development runtime against the checkout. Do
not bypass the root runner by treating the `/mnt/...` view or the WSL shadow as
an interactive Linux checkout. In particular, never run WSL Git in either
location. Maintainer-only tools may be invoked through the managed WSL driver
when their authoritative documentation says so, but that does not make their
output a release or test gate.

Never encode this workstation's drive, clone path, WSL distribution, WSL user,
home directory, or Conda location as a public default. Discover them or honor
the documented `cde2.ps1` parameters and `CDE2_*` environment overrides.

## Public workflow and documentation authority

The root [QUICKSTART_zh-CN.md](QUICKSTART_zh-CN.md) is the daily authority.
Use these detailed pages for their stated subjects:

- [docs/windows-wsl-install.md](docs/windows-wsl-install.md): machine and
  dependency installation;
- [docs/build-test.md](docs/build-test.md): build, artifact, and test contracts;
- [docs/runtime-protocol.md](docs/runtime-protocol.md): runtime architecture and
  protocol behavior;
- [docs/source-release.md](docs/source-release.md): local source releases;
- [docs/wsl_development.md](docs/wsl_development.md): Windows/WSL boundaries.

README files are overview/navigation pages. `docs/current_progress.md`,
`docs/CLAUDE-legacy.md`, and dated material under `docs/superpowers/` are
historical handoff records, not operating instructions. Any historical note
that names a repository-local `.conda`, a tracked `static/` directory,
`config-v1.json`, a Windows `JoltConsumer.exe`, or a live OneDrive checkout is
obsolete.

The only collaborator-facing Windows entry is:

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 start
.\cde2.ps1 stop
.\cde2.ps1 package
```

`.\cde2.ps1 version` is the read-only identity query for both Git checkouts and
extracted source releases. Compatibility wrappers may remain for one migration
cycle only when they forward to `cde2.ps1` and print a deprecation warning; do
not document or extend them as alternate workflows.

There is no top-level `setup` or `install` command. There is no tracked
frontend build output and no `build -UpdateStatic`; `build` installs a complete
immutable runnable version outside the checkout. Do not recreate a tracked
`static/` tree, a repository-local runtime, or a second public bootstrap path.

## Repository layout

| Path | Ownership |
|---|---|
| `src/cde2/` | First-party Python packages: Dashboard, Operator, streams, runtime helpers, and native maneuvers |
| `src/frontend/` | First-party Vue 3/TypeScript/Pinia/Three.js frontend |
| `src/native/jolt_consumer/` | First-party native Jolt consumer integration |
| `third_party/jolt/` | Vendored Jolt Physics source and license |
| `third_party/rebound/` | Vendored REBOUND source and license |
| `third_party/reboundx/` | Vendored REBOUNDx source and license |
| `third_party/ephemeris/` | Tracked upstream kernel manifest/documentation plus ignored, manifest-verified, read-only local raw kernels |
| `tests/` | Unit, integration, contract, native, Windows, and frontend tests |
| `examples/` | Tracked, reusable inputs and replays |
| `resources/` | Tracked first-party reference data and metadata only, including ephemeris body constants; never upstream kernel binaries or caches |
| `config/environments/` | Maintainable Conda YAML specifications and exact platform locks |
| `tools/` | Build, WSL, runtime, release, ephemeris, benchmark, and scenario tooling |
| `temp/` | Ignored, disposable local scratch; ephemeris caches use `temp/ephemeris/` logically |
| `docs/` | Detailed documentation and explicitly historical records |

Do not reintroduce first-party Python modules or tests at repository root.
Generated frontend assets, Python bytecode, `node_modules`, native build trees,
test reports, logs, and runtime state must remain in their managed ignored or
external locations. The only upstream ephemeris binaries allowed in the source
checkout are manifest-verified, machine-local, read-only files under
`third_party/ephemeris/kernels/`; they are ignored and never enter Git or a
source release. Rebuildable ephemeris downloads, generated snapshots and
REBOUND outputs, candidate rails, and test data belong under logical
`temp/ephemeris/`, not `resources/` or `data/`. A rail explicitly adopted for
long-term runtime use belongs at logical `data/rails/`, which maps physically
to `<DataRoot>/rails/`; it is durable user/machine state, never source content.

`third_party/ephemeris/kernels.manifest.json` is the authority for every local
raw kernel admitted under `third_party/ephemeris/kernels/`. A raw file must be
downloaded or imported into a temporary location, validated for its expected
byte count, SHA-256, and required SPICE structure, atomically promoted, and
made read-only. Never consume, rename into place, commit, package, or silently
trust an unverified kernel. Download `.part` files and all derived snapshots,
REBOUND inputs, candidate rails, and ephemeris test data belong under logical
`temp/ephemeris/`. The checkout must not grow a generic `data/ephemeris/`
compatibility tree or a source-local `data/rails/` authority.

## Runtime and state layout

`tools/build/dev.py` performs a managed one-way sync from the Windows source to
a Linux-native per-checkout shadow:

```text
${XDG_STATE_HOME:-$HOME/.local/state}/cde2_web/<source-path-hash>/workspace
```

`CDE2_WSL_STATE_ROOT` or root `-StateRoot` may select another absolute native
WSL path. Source and state must not contain each other. Synchronization keeps
its lock, manifest, race checks, atomic replacement, symlink checks, and shadow
tamper detection.

A successful build installs the immutable Linux payload under
`${XDG_DATA_HOME:-$HOME/.local/share}/cde2/installations/<config>/<runtime-digest>`
and mutable per-checkout runtime state under the checkout state root. On this
workstation, the default Windows installation/output root is the sibling
`D:\Code\cde2_runtime`; public tooling derives the sibling path from the clone
unless `-InstallRoot`/`CDE2_INSTALL_ROOT` overrides it. Persistent user data
defaults to `<InstallRoot>\data`; `-DataRoot`/`CDE2_DATA_ROOT` changes only that
durable-data root, including formally adopted rails under logical
`data/rails/`. Disposable runtime products default to `<InstallRoot>\temp`;
`-TempRoot`/`CDE2_TEMP_ROOT` changes only that cache root. Installed-runtime
ephemeris cache paths are logical
`temp/ephemeris/...` and map physically to
`<InstallRoot>\temp\ephemeris\...`. Direct source-maintainer tooling uses the
checkout's ignored `temp/ephemeris/` instead.

`ephemeris.convert` must write its generated JSON snapshot, REBOUND input, and
candidate rail only under logical `temp/ephemeris/`. The explicit
"adopt generated Rail" action must validate the complete candidate, stage the
durable copy inside the selected DataRoot, atomically promote it to logical
`data/rails/`, and only then update streamer/Jolt configuration. A failed
validation or promotion must leave both the previously adopted rail and active
configuration unchanged. Generation alone is never adoption.

The Windows install root contains the version selector/dispatcher, immutable
content-addressed installations, durable `data`, disposable `temp`, and local
release output under `packages`. On this workstation that root currently
resolves to `D:\Code\cde2_runtime`, but sibling derivation and
`-InstallRoot`/`CDE2_INSTALL_ROOT` are the public contract. Never edit an
immutable installation in place, copy generated files back into source, or
place install/data/temp roots inside the checkout. `-EphemerisRoot` or
`CDE2_EPHEMERIS_ROOT` may select another local Windows ephemeris authority;
its manifest and kernel rules remain unchanged.

Native maneuvers live in `src/cde2/maneuvers/` and run in WSL with the vendored
REBOUND IAS15 integrator. The module owns thrust, propellant, direction frames,
event boundaries, preview isolation and plan revisions; it must not implement
a second orbital integrator. Dynamic spacecraft use physical dry/fuel mass
separate from their REBOUND test-particle gravitational mass. Kinematic rails
cannot maneuver. Units must come from metadata or explicit input units, never
from display scaling.

Portable plans belong under `<DataRoot>/maneuvers/`. Saving or loading a plan
does not arm it. Execution requires a fresh preview and explicit confirmation.
Live revisions take effect at a confirmed future boundary; already consumed
fuel and executed history remain immutable. Preserve the renderer-independent
`ManeuverEditorPort` and stable node IDs for future KSP-style visual handles.

GMAT is no longer a runtime, build, test, packaging, or environment dependency.
Do not reinstall or invoke it through CDE2. Preserve old machine-local GMAT
installations, workers and credentials as rollback state; do not delete them
automatically. Never store machine paths, environments, or secrets in Git.

## Build and test rules

Daily validation is `doctor`, `build`, then `test`. A high-level command must
perform only one initial source sync. `build` compiles/checks Python, performs
strict frontend checks and a production build, builds Release JoltConsumer,
assembles and verifies an immutable Linux payload, installs the matching Windows
launcher, and records content-addressed manifests. It does not run tests or
modify source files.

The WSL Conda environment must come from the exact Linux lock in
`config/environments/`. Install vendored REBOUND and then REBOUNDx in two
separate operations; REBOUNDx depends on the already installed REBOUND headers.
Do not install PyPI `rebound` and do not merge the two packages into one pip
transaction.

`test` requires a current matching build and is the full gate. Missing or
skipped Jolt TCP e2e, Playwright, or native maneuver acceptance is failure.
Native acceptance includes real REBOUND/Rail TCP execution, preview/live
numerical agreement, live revision boundaries, fuel accounting, prediction
process crash isolation, and 100 repeated preview/commit/execution cycles.
`test -Quick` is an edit-loop check, never a release gate. If source, toolchain,
configuration, or runtime inputs change, rebuild; never copy an artifact from
another clone or edit a manifest.

Run acceptance checks from Windows through the root entry:

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
```

Direct `pytest`, Playwright, frontend, native, or internal driver invocations
may help diagnose a narrowly scoped failure, but they never satisfy the project
gate and must not replace the matching high-level command. After a source or
tooling change, rebuild before the full test gate; after runtime orchestration
changes, also exercise `start -NoBrowser`, `Ctrl+C`, and idempotent `stop`.

Source and release identity deliberately include the tracked ephemeris kernel
manifest, but exclude ignored raw kernel bytes and all `temp/ephemeris/`
caches. Changing the manifest makes an existing build stale; downloading,
removing, or regenerating machine-local raw/cache files does not change source
identity. Gitless release identity follows the same rule. Never weaken these
exclusions to hash multi-gigabyte machine state, and never omit the tracked
manifest from identity or freshness checks.

## Source package rules

`package` is a release gate, not a generic archive command. It may run only
from a Git checkout whose worktree is completely clean, including no untracked
files, and whose HEAD has exactly one `vMAJOR.MINOR.PATCH` SemVer tag. It must
use the same Release build and full `test` implementation, verify deterministic
archive contents and extraction in a fresh path/state, and fail rather than
relax any missing native, Playwright, or maneuver gate. An extracted Gitless source
release may run `doctor/build/test/start/stop/version`, but it may not create
another package.

Source packages include the tracked ephemeris manifest, attribution, first-
party metadata, vendored source/licenses, and reviewed examples. They exclude
raw ephemeris kernels, every `temp/` cache, GMAT runtimes/workers/environments,
tokens, installation trees, logs, untracked files, and native/generated build
products. Package output belongs under `<InstallRoot>\packages`, not inside the
checkout, and packaging never uploads or publishes it remotely.

## Runtime architecture and safety

`start` runs the installed immutable version, not mutable source. It starts the
WSL Operator, Dashboard + REBOUND JSONL
chain, and a separate REBOUND binary + Jolt chain. All listeners remain on
`127.0.0.1`. Unknown port owners cause a hard failure; do not switch to
`0.0.0.0` or kill an unverified process. `Ctrl+C` and `stop` may stop only
components proven to belong to the current run.

Readiness is all-or-nothing: do not open the Dashboard or report success until
installation identity, Operator, Dashboard, JSONL
stream, Jolt listener/client, and binary producer have passed their checks. On
partial failure, roll back only processes created by that invocation, in
reverse order. Preserve the recorded run ID/PID ownership evidence; never use
port number alone as authority to terminate a process.

REBOUND is the orbital integrator. Jolt is the authority for physical
contact/collision events. Dashboard code must not infer production collision
events from distance thresholds, orbit crossings, table state, or REBOUND-only
callbacks. The current binary Jolt demo logs authoritative events; routing
those events into the Dashboard is explicitly future work.

Keep high-rate protocol `time`/`t` fields as relative seconds. Optional absolute
time belongs in stream-level `time_basis` metadata with
`UTCGregorian`. Keep large SPICE/rail bodies kinematic; use REBOUND, Jolt, or a
dedicated flight-dynamics backend for dynamic entities. A committed maneuver
must reach the runtime authority and return through streamed state; a
frontend-only offset is only a preview.

Operator state belongs under the installed runtime state root, using
`operator/config-v4.wsl.json`. Older v1/v2/v3 files are migration inputs only and
must remain preserved/read-only during migration.

## Git and scope boundaries

Preserve unrelated dirty-worktree changes. Use Windows Git for all authored Git
operations. Do not commit generated runtime data or delete old state, GMAT
runtimes, workers, or rollback checkouts automatically.

Do not commit `third_party/ephemeris/kernels/` or `temp/ephemeris/`. The tracked
ephemeris kernel manifest, upstream attribution, first-party body metadata, and
small reviewed examples are source; raw upstream kernels and derived caches are
machine state. A generated rail becomes durable runtime data only through the
documented atomic promotion into logical `data/rails/`; a generated result may
be treated as source only after separate intentional review and promotion to
`examples/` or another documented tracked-data location.

Unreal-specific code is out of scope. UE plugins, host projects, Unreal bridge
services, `rebound_unreal_bridge.py`, UnrealJolt integration, and Unreal tests
belong in `cde2_unreal`, never in this repository.
