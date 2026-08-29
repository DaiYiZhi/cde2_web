#!/usr/bin/env bash
set -euo pipefail

decode_argument() {
    local token=$1
    local encoded
    local value_with_sentinel
    if [[ $token != b* ]]; then
        printf 'Invalid encoded argument prefix passed by tools/wsl/run.ps1\n' >&2
        exit 65
    fi
    encoded=${token#b}
    if ! value_with_sentinel="$(printf '%s' "$encoded" | base64 --decode && printf x)"; then
        printf 'Invalid Base64 argument passed by tools/wsl/run.ps1\n' >&2
        exit 65
    fi
    DECODED_ARGUMENT=${value_with_sentinel%x}
}

DECODED_ARGUMENT=
decode_argument "${1:?missing encoded WSL workspace path}"
workspace=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded WSL state root}"
state_root=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded WSL install root}"
install_root=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded Conda base}"
conda_base=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded Conda prefix}"
conda_prefix=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded build config}"
build_config=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded WSL distro}"
wsl_distro=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing encoded WSL user}"
wsl_user=$DECODED_ARGUMENT
shift
arguments=()
for encoded in "$@"; do
    decode_argument "$encoded"
    arguments+=("$DECODED_ARGUMENT")
done
conda_env=cde2-wsl

if [[ ! -d "$workspace" ]]; then
    printf 'WSL workspace does not exist: %s\n' "$workspace" >&2
    exit 66
fi
if [[ ! -f "$workspace/tools/build/dev.py" ]]; then
    printf 'tools/build/dev.py does not exist in WSL workspace: %s\n' "$workspace" >&2
    exit 66
fi

environment_free=false
if [[ ${arguments[0]:-} == doctor || ${arguments[0]:-} == source-digest ]]; then
    environment_free=true
fi

# Capture Windows Git before removing the inherited Windows PATH. Only its
# directory is restored; Linux `git` remains shadowed by tools/wsl/bin/git.
windows_git_executable=$(command -v git.exe || true)

if [[ -z $conda_base ]]; then
    conda_command=$(command -v conda || true)
    if [[ -n $conda_command ]]; then
        conda_base=$(conda info --base 2>/dev/null || true)
    fi
fi
if [[ -z $conda_base ]]; then
    for candidate in \
        "$HOME/.local/share/anaconda3" \
        "$HOME/anaconda3" \
        "$HOME/miniconda3"
    do
        if [[ -f "$candidate/etc/profile.d/conda.sh" ]]; then
            conda_base=$candidate
            break
        fi
    done
fi
if [[ -n $conda_base && $conda_base != /* ]]; then
    printf 'CDE2_WSL_CONDA_BASE must be an absolute WSL path: %s\n' "$conda_base" >&2
    exit 64
fi
if [[ -n $conda_prefix && $conda_prefix != /* ]]; then
    printf 'CDE2_WSL_CONDA_PREFIX must be an absolute WSL path: %s\n' "$conda_prefix" >&2
    exit 64
fi

project_env_active=false
if [[ -n $conda_base && -f "$conda_base/etc/profile.d/conda.sh" ]]; then
    # shellcheck disable=SC1090
    source "$conda_base/etc/profile.d/conda.sh"
    conda_target=${conda_prefix:-$conda_env}
    if conda activate "$conda_target" >/dev/null 2>&1; then
        project_env_active=true
        # Persist the resolved prefix rather than the user-facing environment
        # name so the immutable launcher cannot drift if Conda defaults change.
        conda_prefix=$CONDA_PREFIX
    fi
fi

if [[ $project_env_active == false && $environment_free == false ]]; then
    printf 'The %s Conda environment is unavailable. Create it from config/environments/conda-lock-linux-64.txt as documented in docs/windows-wsl-install.md, then set CDE2_WSL_CONDA_BASE if Conda is not discoverable.\n' "$conda_env" >&2
    exit 69
fi

# WSL normally appends the Windows PATH. Restrict this process to the active
# Linux environment plus Linux system tools so npm/python/cmake cannot fall
# through to Windows installations.
linux_path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
if [[ $project_env_active == true ]]; then
    linux_path="$CONDA_PREFIX/bin:$linux_path"
fi
export PATH="$workspace/tools/wsl/bin:$linux_path"
if [[ -n $windows_git_executable ]]; then
    windows_git_dir=${windows_git_executable%/*}
    export PATH="$PATH:$windows_git_dir"
fi
hash -r

export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
export CDE2_BUILD_CONFIG=$build_config
export CDE2_WSL_DISTRO=${wsl_distro:-${WSL_DISTRO_NAME:-}}
export CDE2_WSL_USER=${wsl_user:-$(id -un)}
if [[ -n $conda_prefix ]]; then
    export CDE2_WSL_CONDA_PREFIX=$conda_prefix
else
    unset CDE2_WSL_CONDA_PREFIX || true
fi
if [[ -n $state_root ]]; then
    export CDE2_WSL_STATE_ROOT=$state_root
else
    unset CDE2_WSL_STATE_ROOT || true
fi
if [[ -n $install_root ]]; then
    export CDE2_WSL_INSTALL_ROOT=$install_root
else
    unset CDE2_WSL_INSTALL_ROOT || true
fi
if [[ -n $conda_base ]]; then
    export CDE2_WSL_CONDA_BASE=$conda_base
    # Temporary compatibility for local callers that used the pre-standard
    # variable while the root dispatcher migrated.
    export CDE2_CONDA_BASE=$conda_base
fi
# Node's proxy bypass matching does not consistently understand `127.*`.
# Put exact loopback hosts first so Playwright can reach its WSL Vite server.
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"

if [[ $project_env_active == true ]]; then
    python_path=$(command -v python || true)
    case "$python_path" in
        "$CONDA_PREFIX"/bin/python) ;;
        *)
            printf 'Active Python is outside the %s Conda environment: %s\n' "$conda_env" "$python_path" >&2
            exit 69
            ;;
    esac
else
    python_path=$(command -v python3 || command -v python || true)
    if [[ -z $python_path ]]; then
        printf 'This environment-free command requires a system python3 when the %s environment is unavailable\n' "$conda_env" >&2
        exit 69
    fi
fi

cd -- "$workspace"
exec "$python_path" tools/build/dev.py --root "$workspace" "${arguments[@]}"
