# Windows Codex And Debian WSL Development Environment

`cde2_web` uses one Windows source tree and a Linux-native execution shadow.
The only writable source/Git root is `D:\Code\cde2_web`; Codex file editing
and every Git operation happen in Windows. Debian WSL sees those source files at
`/mnt/d/Code/cde2_web` and exclusively runs Linux builds, tests, package
management, shell scripts, and backend processes.

Linux-only dependencies and untracked generated state never live in the
Windows source tree.
`scripts/dev.py` synchronizes source into `$CDE2_WSL_STATE_ROOT/workspace` on
ext4. `CDE2_WSL_STATE_ROOT` defaults to
`/home/codexdev/.local/state/cde2_web`. Do not mix Windows and Linux
`node_modules`, virtual/Conda environments, CMake trees, caches, or native
binaries.

The supported local environment uses the official Anaconda Distribution Linux installer
and the repository-owned `environment-wsl.yml`. Docker is not the primary
runtime. A container may be added later as an optional no-GMAT CI profile, but
it must not replace this host WSL environment.

## Active Codex Project And Source Boundary

Open this Windows directory in Codex:

```text
D:\Code\cde2_web
```

At the beginning of a new task, verify the Windows workspace before editing:

```powershell
Set-Location D:\Code\cde2_web
(Get-Location).Path
git rev-parse --show-toplevel
```

Both paths must resolve to `D:\Code\cde2_web`. Do not use Linux `git` or issue
interactive Git commands from WSL. The driver may invoke Windows `git.exe`
through WSL interop for read-only root, revision, and status verification. For
normal Windows Codex work, dispatch Linux commands without manually recreating
the environment contract:

```powershell
.\tools\wsl-run.ps1 -DevArguments @("doctor", "--profile", "wsl")
.\tools\wsl-run.ps1 -DevArguments @("bootstrap-python")
.\tools\wsl-run.ps1 -DevArguments @("bootstrap-frontend")
.\tools\wsl-run.ps1 -DevArguments @("check", "--config", "Release")
.\tools\wsl-run.ps1 -DevArguments @("test", "--config", "Release", "--full")
```

The maintained PowerShell wrappers under `scripts/` call this same dispatcher;
they are supported WSL frontends, not Windows-native build implementations.
For Linux work, open Debian WSL and use the same source through:

```bash
cd /mnt/d/Code/cde2_web
pwd -P
findmnt -T . -no SOURCE,FSTYPE,TARGET
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
mkdir -p "$CDE2_WSL_STATE_ROOT"
findmnt -T "$CDE2_WSL_STATE_ROOT" -no SOURCE,FSTYPE,TARGET
```

The source path should be `/mnt/d/Code/cde2_web` on a Windows-shared filesystem
such as `9p`, `drvfs`, or `fuseblk`; that is expected because it is the same
Windows source tree. The state root must resolve to the native Linux filesystem
(`ext4` on the accepted workstation). Never edit the generated executor shadow
or use Linux `git` in `$CDE2_WSL_STATE_ROOT/workspace`.
The old `/home/codexdev/projects/CDE2/cde2_web` and OneDrive checkouts are
frozen rollback-only trees. `cde2_wsl` is a Codex project alias, not another
repository; do not create `D:\Code\cde2_wsl`.

## Install Anaconda Without sudo

Download the Linux x86-64 installer from Anaconda's official archive (using the
Windows browser is fine), verify the published SHA-256, and install it under the
current WSL user's home directory. The command does not call `sudo` or modify a
system directory:

```bash
sha256sum /mnt/c/Users/<windows-user>/Downloads/Anaconda3-<version>-Linux-x86_64.sh
bash /mnt/c/Users/<windows-user>/Downloads/Anaconda3-<version>-Linux-x86_64.sh \
  -b -p "$HOME/.local/share/anaconda3"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
```

Use an installer published under `repo.anaconda.com/archive`; do not substitute
a Miniforge installer for this workflow. The large installer may be retained as
an offline recovery artifact. It is never copied into the repository.

## Create the Project Environment

Run environment creation from the WSL view of the source root. The bootstrap
commands synchronize into the native shadow before installing Linux
dependencies:

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
python scripts/dev.py bootstrap-frontend
```

The named `cde2-wsl` environment provides Python 3.11, Node.js 24, npm,
CMake, Ninja, a C++ compiler toolchain, pip, and the Python runtime/test
dependencies. It is independent of the old Windows `.conda/` directory; never
copy that environment or a Windows `node_modules/` tree into WSL. The Linux
`node_modules` tree belongs in the shadow/state root, not beside the Windows
source files.

Some official Conda builds perform a defaults-channel terms check before they
honor the YAML `nodefaults` entry. Do not accept repository terms implicitly on
another person's behalf. If that preflight appears, point `CONDARC` at a small
temporary config containing only `channels: [conda-forge]`,
`channel_priority: strict`, and `default_channels: []`, then run the same
`conda env create --file environment-wsl.yml` command. Finish with the ordered
bootstrap command; do not install REBOUND and REBOUNDx in one pip transaction:

```bash
CONDARC=/tmp/cde2-condarc-wsl.yml conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
```

To reconcile an existing environment after the YAML changes:

```bash
conda env update --name cde2-wsl --file environment-wsl.yml --prune
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
```

Install Linux frontend dependencies and the Playwright Chromium binary after
activating the environment by using the shadow-aware bootstrap:

```bash
python scripts/dev.py bootstrap-frontend
```

The project setup itself does not depend on `sudo`. If Playwright reports a
missing host shared library, treat that as WSL image provisioning rather than
silently running `install-deps` from a project script.

## Validate and Build

`scripts/dev.py` is the canonical Debian WSL command driver. Invoke it from
`/mnt/d/Code/cde2_web`; it owns synchronization to the native shadow:

```bash
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py test --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

Command responsibilities:

- `doctor` validates WSL2, the Windows source mapping, the native ext4 state
  root/shadow, the active named Conda environment, Python 3.11, Node 24, CMake,
  Ninja, the C++ compiler, and required Python imports. Git remains a Windows
  responsibility; its read-only source probe uses Windows `git.exe` through
  WSL interop, never Linux `git`.
- `bootstrap-python` installs the vendored Linux REBOUND packages in order;
  `bootstrap-frontend` installs Linux `node_modules` in the workspace shadow
  and Playwright Chromium at `$CDE2_WSL_STATE_ROOT/playwright` under the native
  state root.
- `check` compiles first-party Python, runs the isolated frontend check, and
  executes portable build-configuration regressions.
- `test` runs `check`, Playwright frontend tests, protocol/runtime tests,
  Operator tests, and GMAT bridge tests discovered in the repository.
- `build-jolt` configures Jolt with Ninja on a fresh Linux build tree and
  normalizes the runtime artifact under
  `temp/bin/linux/<Config>/JoltConsumer`.
- `build-frontend` is the only exception to the Windows file-editing boundary:
  it builds in Linux and deliberately exports generated tracked files to the
  Windows source tree's `static/`; do not use it as a routine type check. All
  other source-file edits remain Windows operations.
- `exec -- <command>` runs an approved direct Linux runtime or script in the
  synchronized shadow. It does not export arbitrary generated files back to
  `D:\Code\cde2_web`; promote intentional source changes with a Windows file
  operation. `build-frontend` is the sole deliberate Linux-to-Windows export
  for generated tracked `static/` assets.

Run the canonical Jolt artifact and forward its normal CLI arguments after
`--`:

```bash
python scripts/dev.py run-jolt --config Release -- \
  --rails temp/rails/solar_system_de440.trk \
  --physics-dt 0.0166667 \
  --time-scale 3600
```

The normalized WSL artifact uses this canonical layout beneath
`$CDE2_WSL_STATE_ROOT/workspace`:

```text
Linux build tree: temp/build/linux/jolt-consumer/Release/
Linux runtime:    temp/bin/linux/Release/JoltConsumer
```

NASA GMAT remains in the pinned, non-authoritative Windows worker runtime
mirror. The WSL runtime must reach it through the loopback bridge; it must not
copy or execute the Windows GMAT installation inside the Linux shadow.
Conversely, the Windows worker does not install frontend dependencies or
build/run JoltConsumer.

## Daily Start, Shutdown, and Recovery

The environment and dependencies already exist on the accepted workstation.
For a normal development session, start Debian WSL, activate them, and validate
the Windows source plus native shadow instead of recreating the environment:

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda activate cde2-wsl
python scripts/dev.py doctor --profile wsl
python scripts/dev.py exec -- python launcher.py
```

The Operator binds to `http://127.0.0.1:8787`. The WSL launcher intentionally
does not start the Windows browser, so open that URL manually. Closing the tab
does not stop the Operator or its children; use the explicit shutdown action
or Ctrl+C in the terminal that launched it.

The Windows GMAT worker is an independent, explicitly started process:

- A running worker is expected to survive `wsl --shutdown`; after WSL starts
  again, return to `/mnt/d/Code/cde2_web`, reactivate `cde2-wsl`, run the
  doctor, start the Operator through `dev.py exec`, and verify bridge health in
  the GMAT page.
- A full Windows restart does not auto-start the worker. Run
  `.\scripts\start_gmat_bridge.ps1` from the dedicated Windows worker runtime
  mirror, then verify health from WSL.
- The worker and every WSL listener stay on `127.0.0.1`. Never expose them on
  `0.0.0.0` as a networking workaround.

With WSL mirrored networking, a port that the Windows browser recently used
can remain reserved briefly after a clean WSL shutdown even when `ss` shows no
listener. Port `8787` took about 28 seconds to become bindable in acceptance
testing. Wait and retry for a short bounded period; do not start a duplicate
Operator or change its bind address.
