#!/usr/bin/env bash
set -euo pipefail

conda_script=/home/codexdev/.local/share/anaconda3/etc/profile.d/conda.sh
conda_env=cde2-wsl
workspace=/mnt/d/Code/cde2_web

if [[ ! -f "$conda_script" ]]; then
    printf 'Conda activation script does not exist: %s\n' "$conda_script" >&2
    exit 69
fi
if [[ ! -d "$workspace" ]]; then
    printf 'CDE2 Windows workspace does not exist: %s\n' "$workspace" >&2
    exit 66
fi

source "$conda_script"
conda activate "$conda_env"

export PATH="$workspace/tools/wsl-bin:$CONDA_PREFIX/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export PYTHONNOUSERSITE=1
export CDE2_WSL_STATE_ROOT=/home/codexdev/.local/state/cde2_web
export TMPDIR="$CDE2_WSL_STATE_ROOT/tmp"
export PYTHONPYCACHEPREFIX="$CDE2_WSL_STATE_ROOT/pycache"
export PLAYWRIGHT_BROWSERS_PATH="$CDE2_WSL_STATE_ROOT/playwright"
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"
mkdir -p -- "$TMPDIR" "$PYTHONPYCACHEPREFIX"

windows_git_dir='/mnt/c/Program Files/Git/cmd'
if [[ -x "$windows_git_dir/git.exe" ]]; then
    export PATH="$PATH:$windows_git_dir"
fi
hash -r

python_path=$(command -v python || true)
case "$python_path" in
    "$CONDA_PREFIX"/bin/python) ;;
    *)
        printf 'Active Python is outside the %s Conda environment: %s\n' "$conda_env" "$python_path" >&2
        exit 69
        ;;
esac

cd -- "$workspace"
if (($#)); then
    exec "$@"
fi
exec bash -i
