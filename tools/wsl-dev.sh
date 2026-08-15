#!/usr/bin/env bash
set -euo pipefail

decode_argument() {
    local token=$1
    local encoded
    local value_with_sentinel
    if [[ $token != b* ]]; then
        printf 'Invalid encoded argument prefix passed by tools/wsl-run.ps1\n' >&2
        exit 65
    fi
    encoded=${token#b}
    if ! value_with_sentinel="$(printf '%s' "$encoded" | base64 --decode && printf x)"; then
        printf 'Invalid Base64 argument passed by tools/wsl-run.ps1\n' >&2
        exit 65
    fi
    DECODED_ARGUMENT=${value_with_sentinel%x}
}

DECODED_ARGUMENT=
decode_argument "${1:?missing encoded WSL workspace path}"
workspace=$DECODED_ARGUMENT
shift
arguments=()
for encoded in "$@"; do
    decode_argument "$encoded"
    arguments+=("$DECODED_ARGUMENT")
done
conda_script=/home/codexdev/.local/share/anaconda3/etc/profile.d/conda.sh
conda_env=cde2-wsl

if [[ ! -d "$workspace" ]]; then
    printf 'WSL workspace does not exist: %s\n' "$workspace" >&2
    exit 66
fi
if [[ ! -f "$conda_script" ]]; then
    printf 'Conda activation script does not exist: %s\n' "$conda_script" >&2
    exit 69
fi

source "$conda_script"
conda activate "$conda_env"

# WSL normally appends the Windows PATH. Restrict this process to the active
# Linux environment plus Linux system tools so npm/python/cmake cannot fall
# through to Windows installations.
export PATH="$workspace/tools/wsl-bin:$CONDA_PREFIX/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export PYTHONNOUSERSITE=1
export CDE2_WSL_STATE_ROOT=/home/codexdev/.local/state/cde2_web
export TMPDIR="$CDE2_WSL_STATE_ROOT/tmp"
export PYTHONPYCACHEPREFIX="$CDE2_WSL_STATE_ROOT/pycache"
export PLAYWRIGHT_BROWSERS_PATH="$CDE2_WSL_STATE_ROOT/playwright"
# Node's proxy bypass matching does not consistently understand `127.*`.
# Put exact loopback hosts first so Playwright can reach its WSL Vite server.
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"
mkdir -p -- "$TMPDIR" "$PYTHONPYCACHEPREFIX"

# Git authority stays on Windows. Expose only Windows Git, not the general
# Windows PATH inherited by WSL.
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
if [[ ! -f scripts/dev.py ]]; then
    printf 'scripts/dev.py does not exist in WSL workspace: %s\n' "$workspace" >&2
    exit 66
fi

exec python scripts/dev.py --root "$workspace" "${arguments[@]}"
