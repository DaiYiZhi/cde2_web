# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

The project's standing rules live in `AGENTS.md` and are imported here so there is a single source of truth:

@AGENTS.md

## Running commands from Claude Code on this machine

Claude Code's Bash tool is Git Bash on Windows. The Windows `PATH` includes Anaconda Python, Node, and CMake, but
AGENTS.md forbids using them for this project. Never run `python`, `pip`, `pytest`, `npm`, `npx`, `cmake`, or native
binaries directly. Route everything through the Windows PowerShell runner, which syncs the source into the managed WSL
shadow and runs there:

```bash
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./cde2.ps1 doctor
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./cde2.ps1 build -Config Release
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./cde2.ps1 test -Quick            # edit loop only
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./cde2.ps1 test -Config Release   # full gate
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./cde2.ps1 start -NoBrowser       # foreground; stop with `stop`
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ./cde2.ps1 stop
```

`test` does not rebuild. If you changed a runtime input (source, config, lock, or build tooling), run `build` first or
`test` fails as stale. Builds and full tests are slow, so give them long timeouts or run them in the background.

### Running a single test (diagnostic only)

`tools/wsl/run.ps1` with `exec` runs one command in the synced WSL shadow. The root gate still decides whether a change
passes; this is only for a faster loop. From PowerShell:

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "bash", "-lc",
  'export PYTHONPATH="$PWD/src"; python -m pytest -q tests/unit/test_time_basis.py -k <name>'
)
```

Frontend commands run the same way with `cd src/frontend && npm run typecheck` or
`npx playwright test <file>.spec.ts`. The config's `testDir` is `tests/frontend/`. Playwright and native tests need a current build: native
tests consume the built `JoltConsumer` and `libcde2_flight_core.so`, and the `test` action sets
`PLAYWRIGHT_BROWSERS_PATH`. The test orchestration lives in `tools/build/dev.py`. It defines `QUICK_TESTS`, runs each
first-party pytest file as its own process, and runs `tests/native/test_e2e_tcp.py` separately as a no-skip gate.

## Architecture overview

Process topology (all on `127.0.0.1`, started by the Operator's `workflow.startDemo`):

```text
Operator (cde2.operator, :8787)  supervises everything below; owns config-v4 and process ownership records

cde2.streams.rebound (one live simulation, control :7778)
  -> TCP JSONL :7777 -> cde2.dashboard (:8788, WebSocket /ws) -> browser
  -> binary catalog and physical samples :7780 -> JoltConsumer (C++) -> collision logs
```

- `src/cde2/streams/`: producers. `rebound.py` handles REBOUND scenes, `rails.py` samples kinematic SPICE rails
  (`CDE2TRK1`) with dynamic overlays, and `jolt_output.py` publishes live REBOUND states to Jolt. `binary.py` also supports standalone fixed-catalog streams. `native_maneuvers.py` connects the streamers to the
  maneuver service.
- `src/cde2/maneuvers/`: plan model, storage, isolated preview processes, and the service that owns
  preview/confirm/revision semantics. `native.py` binds to the C++ flight core.
- `src/native/jolt_consumer/`: `JoltConsumer.cpp`, the Jolt collision authority. `flight_core/` is a separately
  configured C++ numerical library (IAS15 flight/rail/plan math) loaded from Python. It is built separately so it
  doesn't inherit Jolt's float-optimization flags.
- `src/cde2/dashboard/`: JSONL ingest (`feed.py`), grouping, orbital enrichment, and the aiohttp server. The per-client
  bounded outbox coalesces `state`, `maneuver_state`, and `future_trails` snapshots but never reorders or drops
  init/seek/event/ack messages.
- `src/cde2/runtime/`: shared helpers for logical path resolution (`paths.py` maps `examples/`, `resources/`, `data/`,
  `temp/ephemeris/`, and `bin/` prefixes), time basis, timing, and the `CDE2FT1` binary future-trail wire format.
- `src/frontend/`: one Vite project with two entry points, `index.html` (Dashboard, `src/`) and `operator.html`
  (Operator, `src/operator/`). Dashboard state lives in Pinia stores: `stream` (WebSocket, worker, reconnect),
  `workspace` (layout and persistence), `runtime` (timing, seek, maneuver, create-body), and `events`. Components must
  send commands through `useStreamStore().sendCommand()`, never raw WebSocket payloads. Pure logic, such as maneuver
  geometry and projection, lives in `src/domain/`. Panels are registered through `PANEL_MANIFEST`.
- `tools/build/dev.py` implements the WSL side of sync/build/test. `tools/wsl/run.ps1` and `tools/wsl/dev.sh` select
  the distro and environment. `tools/runtime/` assembles and launches the immutable payload.

Key references before touching these areas: the wire protocol and endpoints are in `docs/runtime-protocol.md`, the
maneuver protocol and the `ManeuverEditorPort` / KSP node API are in `docs/native-maneuvers.md`, and the
build/identity/manifest contract is in `docs/build-test.md`. Several docs are in Chinese, including `docs/build-test.md`
and `QUICKSTART_zh-CN.md`.
