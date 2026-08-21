# temp/

This directory is the local scratch area for cde2_web.

Most files under `temp/` are generated outputs and are ignored by git. The exception is `temp/inputs/`, which stores small reusable REBOUND input fixtures used by the web dashboard and tests.

## Layout

```text
temp/
  inputs/          tracked reusable input fixtures
  streams/         ignored JSONL/binary stream outputs
  test-output/     ignored tests and isolated frontend checks
  build/           ignored CMake/native build trees
  vite-cache/      ignored Vite dependency cache
  pycache/         ignored first-party Python bytecode
  gmat-maneuver/   ignored short-lived GMAT responses
  package-stage/   ignored source-package staging
  logs/            ignored runtime/build logs
```

## Tracked Inputs

The main demo input is:

```text
temp/inputs/many_body_100.bin
```

Regenerate it from the repo root:

```powershell
.\.conda\python.exe scripts\create_many_body_input.py `
  --output temp\inputs\many_body_100.bin `
  --n-bodies 100
```

## Cleanup

To clean generated outputs while keeping docs and tracked inputs:

```powershell
Remove-Item -LiteralPath temp\streams,temp\test-output,temp\build,temp\vite-cache,temp\pycache,temp\gmat-maneuver,temp\package-stage,temp\logs -Recurse -Force -ErrorAction SilentlyContinue
```
