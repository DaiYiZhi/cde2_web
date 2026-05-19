# temp/

This directory is the local scratch area for cde2_web.

Most files under `temp/` are generated outputs and are ignored by git. The exception is `temp/inputs/`, which stores small reusable REBOUND input fixtures used by the web dashboard and tests.

## Layout

```text
temp/
  inputs/          tracked reusable input fixtures
  streams/         ignored JSONL/binary stream outputs
  test-output/     ignored test outputs
  build/           ignored CMake/native build trees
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
Remove-Item -LiteralPath temp\streams,temp\test-output,temp\build,temp\logs -Recurse -Force -ErrorAction SilentlyContinue
```
