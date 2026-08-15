# temp/

This directory is the local scratch area for cde2_web.

Most files under `temp/` are generated outputs and are ignored by git. The exception is `temp/inputs/`, which stores small reusable REBOUND input fixtures used by the web dashboard and tests.

## Layout

```text
temp/
  inputs/          tracked reusable input fixtures
  rails/           ignored local CDE2TRK1 rail inputs
  streams/         ignored JSONL/binary stream outputs
  test-output/     ignored tests and isolated frontend checks
  build/           ignored platform-specific CMake/native build trees
  bin/             ignored canonical platform-native runtime binaries
  operator/        ignored profile-specific Operator configuration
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

Regenerate it from the WSL repo root with the official Anaconda Distribution named
environment:

```bash
conda activate cde2-wsl
python scripts/create_many_body_input.py \
  --output temp/inputs/many_body_100.bin \
  --n-bodies 100
```

The WSL Operator writes `temp/operator/config-v2.wsl.json`. A retained
`config-v1.json` is a legacy Windows migration input, not the active WSL
configuration. Linux Jolt builds are normalized by
`python scripts/dev.py build-jolt --config <Config>` to
`temp/bin/linux/<Config>/JoltConsumer`; do not place or select a Windows
`JoltConsumer.exe` in the WSL profile.

## Cleanup

To clean generated outputs while keeping docs and tracked inputs:

```bash
rm -rf -- \
  temp/streams temp/test-output temp/build temp/bin temp/vite-cache \
  temp/pycache temp/gmat-maneuver temp/package-stage temp/logs
```

Do not include `temp/inputs/`, `temp/rails/`, or `temp/operator/` in routine
cleanup. They may contain tracked fixtures, locally copied large inputs, and
the active profile configuration respectively.
