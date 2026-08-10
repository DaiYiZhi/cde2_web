# WSL Development Environment

WSL2 is the primary development and backend runtime for `cde2_web`. Keep the
checkout on the WSL filesystem (for example
`/home/<user>/projects/CDE2/cde2_web`), not under `/mnt/c`, so Git, npm,
Conda, CMake, and native builds use the Linux filesystem.

The supported local environment uses the official Anaconda Distribution Linux installer
and the repository-owned `environment-wsl.yml`. Docker is not the primary
runtime. A container may be added later as an optional no-GMAT CI profile, but
it must not replace this host WSL environment.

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

Run environment creation from the repository root, then install the two
vendored native Python packages through the ordered bootstrap command:

```bash
cd ~/projects/CDE2/cde2_web
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
```

The named `cde2-wsl` environment provides Python 3.11, Node.js 24, npm,
CMake, Ninja, a C++ compiler toolchain, pip, and the Python runtime/test
dependencies. It is independent of the old Windows `.conda/` directory; never
copy that environment or a Windows `node_modules/` tree into WSL.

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

Install repository-local frontend dependencies and the Playwright Chromium
binary after activating the environment:

```bash
npm ci
npx playwright install chromium
```

The project setup itself does not depend on `sudo`. If Playwright reports a
missing host shared library, treat that as WSL image provisioning rather than
silently running `install-deps` from a project script.

## Validate and Build

`scripts/dev.py` is the canonical WSL command driver for the primary checkout:

```bash
python scripts/dev.py doctor --profile wsl
python scripts/dev.py check --config Release
python scripts/dev.py test --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

Command responsibilities:

- `doctor` validates WSL2, a native WSL filesystem, the active named Conda
  environment, Python 3.11, Node 24, CMake, Ninja, the C++ compiler, Git, and
  required Python imports.
- `check` compiles first-party Python, runs the isolated frontend check, and
  executes portable build-configuration regressions.
- `test` runs `check`, Playwright frontend tests, protocol/runtime tests,
  Operator tests, and GMAT bridge tests discovered in the repository.
- `build-jolt` configures Jolt with Ninja on a fresh Linux build tree and
  normalizes the runtime artifact under
  `temp/bin/linux/<Config>/JoltConsumer`.
- `build-frontend` is the explicit release operation that refreshes tracked
  files under `static/`; do not use it as a routine type check.

Run the canonical Jolt artifact and forward its normal CLI arguments after
`--`:

```bash
python scripts/dev.py run-jolt --config Release -- \
  --rails temp/rails/solar_system_de440.trk \
  --physics-dt 0.0166667 \
  --time-scale 3600
```

The normalized WSL artifact uses this canonical layout:

```text
Linux build tree: temp/build/linux/jolt-consumer/Release/
Linux runtime:    temp/bin/linux/Release/JoltConsumer
```

NASA GMAT remains in the dedicated Windows worker checkout. The WSL runtime
must reach it through the loopback bridge; it must not copy or execute the
Windows GMAT installation inside the WSL checkout. Conversely, the Windows
worker does not install frontend dependencies or build/run JoltConsumer.
