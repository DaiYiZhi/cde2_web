# Archived Claude Compatibility Note

> **Archive notice:** this file preserves a compatibility note from the former
> repository layout. It is not an operating guide. Current contributors must
> use `AGENTS.md`, `QUICKSTART_zh-CN.md`, `docs/windows-wsl-install.md`,
> `docs/build-test.md`, `docs/runtime-protocol.md`, and
> `docs/source-release.md`. Historical filenames or commands elsewhere in this
> record must not override those documents.

The architecture constraints below remain useful context, but this file does
not duplicate installation, build, runtime, or release procedures.

## Current authority redirect

On this workstation the accepted writable source/Git root is
`D:\Code\cde2_web`. That path is a workstation fact, not a product
requirement: the public runner supports a clone on any local Windows drive and
in paths containing spaces or Unicode.

Use Windows for source editing and Git. Use the selected WSL2 distribution for
Linux compilation, tests, package management, shell scripts, Node dependencies,
Python environments, and native processes. The mounted Windows clone is only a
launch point; the internal `tools/build/dev.py` module synchronizes execution to
a per-checkout native WSL state root. Never edit or run Linux Git in that
shadow. Frozen WSL and OneDrive checkouts are rollback evidence, not alternate
workspaces.

The only collaborator-facing command entry is root `cde2.ps1`:

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 start
.\cde2.ps1 stop
.\cde2.ps1 package
.\cde2.ps1 version
```

Do not add a root setup/install command. Follow
`docs/windows-wsl-install.md` for machine and dependency installation. Daily
usage belongs in `QUICKSTART_zh-CN.md`; build/test details in
`docs/build-test.md`; runtime/protocol details in `docs/runtime-protocol.md`;
source release details in `docs/source-release.md`. `docs/current_progress.md`
and dated `docs/superpowers/` files are historical handoff records, not current
command references.

## Runtime boundaries

- `src/cde2/operator/` provides the loopback-only Operator at
  `127.0.0.1:8787`; root `cde2.ps1 start` and `cde2.ps1 stop` own its public
  lifecycle.
- The complete demo also serves Dashboard at `127.0.0.1:8788`, runs the JSONL
  REBOUND path, runs an independent Jolt binary path, and uses the authenticated
  Windows GMAT R2026a bridge at `127.0.0.1:8791`.
- GMAT runtime, worker environment, worker payloads, token, downloads, and logs
  live under the current Windows user's local application data, outside the
  checkout. WSL never imports `gmatpy` or launches a Windows GMAT executable.
- Runtime listeners remain loopback-only. Never log or pass the GMAT token in
  an argument or URL.
- `build` produces versioned frontend/Jolt/GMAT artifacts and a source-digest
  manifest in the external immutable runtime. The repository has no tracked
  `static/` output and no `build -UpdateStatic` command.
- `test` is the complete gate and requires real Jolt and GMAT checks;
  `test -Quick` is only a fast developer check.
- `package` is local, deterministic, tracked-source-only packaging from a
  clean checkout at one exact SemVer tag. It does not publish remotely.

## Architecture invariants

REBOUND owns orbital integration and trajectory generation. Jolt owns physical
contact/collision events. The Dashboard must not infer production collisions
from distance, orbit crossing, or table state. Jolt events currently remain in
Jolt/Operator logs; routing them into the Dashboard is future work.

Large solar-system bodies use SPICE-derived kinematic rail caches. Dynamic
ships, probes, debris, and player objects remain runtime-driven. GMAT is used
for eligible high-fidelity future prediction and finite-burn analysis through
the authenticated bridge. High-rate `time`/`t` remains relative seconds;
optional absolute metadata uses GMAT `UTCGregorian` in
`epoch_utcgregorian`.

The Vue 3/Pinia frontend keeps transport in the stream store, persistent UI
state in the workspace store, commands in the runtime store, and bounded event
history in the events store. Components send typed commands through
`useStreamStore().sendCommand()` rather than writing WebSocket payloads
directly. Keep the typed `PANEL_MANIFEST`, worker-owned high-rate stream cache,
and same-origin popout synchronization boundaries intact.

Unreal plugins, Unreal hosts, and Unreal bridges belong in `cde2_unreal`, not
this repository.
