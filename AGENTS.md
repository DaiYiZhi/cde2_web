# AGENTS.md — CDE2 workspace

Web dashboard plus local physics/streaming runtime for CDE2. The root **is** an independent git repository. The copied upstream engine trees under `rebound-main/`, `reboundx-main/`, and `JoltPhysics-master/` are vendored source trees, not separate git repos in this workspace.

## Project layout

| Directory | What | Lang | Build |
|---|---|---|---|
| `dashboard.py`, `server.py`, `data_feed.py`, `static/` | Web dashboard and realtime JSONL receiver | Python + JS | `python dashboard.py --listen 127.0.0.1:7777` |
| `rebound-main/` | N-body gravity integrator (v4.6.0) | C99 + Python | `python setup.py install` or `pip install rebound` |
| `reboundx-main/` | Extra forces for REBOUND (v4.6.1) | C99 + Python | `python setup.py install` (requires REBOUND installed first) |
| `JoltPhysics-master/` | Rigid body physics engine | C++17 + CMake | `cmake` via `Build/` directory; see `Build/README.md` |
| `.conda/` | conda Python 3.11 environment | — | Ignored by ripgrep (`.gitignore` contains `*`) |
| `rebound_to_jolt.py` | **Bridge script (JSONL)** — streams REBOUND trajectories as JSON | Python 3 | No build needed |
| `rebound_binary_stream.py` | **Bridge script (binary)** — high-perf binary protocol streamer | Python 3 | No build needed |
| `tests/test_collision.py` | Collision test — random ICs, dual JSONL+Binary output | Python 3 | No build needed |
| `tests/test_binary_protocol.py` | Binary protocol validator (673 tests) | Python 3 | No build needed |
| `tests/test_e2e_tcp.py` | End-to-end TCP integration test (6 tests) | Python 3 | `temp/build/jolt-consumer/{Config}/JoltConsumer.exe` |
| `build/Debug/JoltConsumer.exe` | C++ TCP consumer — drives Jolt kinematic bodies | C++17 | `cmake --build build --target JoltConsumer` |
| `JoltPhysics-master/JoltConsumer/` | Source for C++ consumer | C++17 | Via `Build/CMakeLists.txt` |

## The bridge: binary protocol (`rebound_binary_stream.py` + `JoltConsumer`)

Ownership: this is **the primary bridge** — a high-efficiency binary pipeline from REBOUND to JoltPhysics.

- **Protocol**: `rebound.jolt.kinematic.binary.v1` — 3 frame types (create_bodies, snapshot, end) on TCP or file.
- **Frame size**: 1000 particles → ~28 KB/frame (vs ~300 KB JSON). C++ side does zero-copy `reinterpret_cast` parsing.
- **C++ consumer**: `JoltConsumer.exe` listens on TCP, creates `EMotionType::Kinematic` bodies, calls `MoveKinematic()` each frame.
- **Key args**: Same as `rebound_to_jolt.py` (t-end, dt-out, position-scale, etc). Binary-specific: `--mode tcp|file`.
- **See `README.md`** for full protocol spec, build instructions, and usage examples.

The original `rebound_to_jolt.py` (JSONL) is preserved as reference.

## Install / build order (critical)

1. `cd rebound-main; pip install -e .`
2. `cd reboundx-main; pip install -e .`  *(depends on step 1)*
3. JoltPhysics is C++ only. Build with CMake (see `JoltPhysics-master/Build/README.md`). `.vscode/settings.json` points cmake at `JoltPhysics-master/Build`.

## Running tests

```powershell
# REBOUND
Set-Location -LiteralPath "rebound-main"
python -m pytest rebound\tests\

# REBOUNDx
Set-Location -LiteralPath "reboundx-main"
python -m pytest reboundx\test\
```

Jolt tests are built via CMake — run the `UnitTests` target after a successful build.

## Environment quirks

- **Windows + conda**: Python comes from `.conda/` (conda env). Use `conda activate` if needed, or rely on the conda python.exe directly.
- **C99 compilation**: REBOUND/REBOUNDx use `-std=c99` (gcc/clang) or MSVC on Windows. On win32 the setup.py sets `'-DLIBREBOUND', '-D_GNU_SOURCE', '-DSERVER'`.
- **Jolt C++17**: Requires Visual Studio 2019+ on Windows, Clang 10+ or GCC 9+. No RTTI, no exceptions.
- **`.conda/.gitignore` = `*`**: The entire conda environment is invisible to ripgrep (used by OpenCode's `glob`/`grep`). Don't try to search it — it's just Python runtime files.
- **Sub-project `.gitignore` files**: Block compiled artifacts (`.o`, `.so`, `.pyc`, `.dll`) — source files (`.py`, `.c`, `.h`, `.cpp`, `.h`) are not blocked. `reboundx-main/.gitignore` also blocks `.vscode/*` and `*.txt`.
