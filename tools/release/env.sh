#!/usr/bin/env bash
set -euo pipefail

usage() {
    printf 'Usage: tools/release/env.sh create <absolute-prefix> [conda-base] | cleanup <absolute-state-root>\n' >&2
    exit 64
}

action=${1:-}
target=${2:-}
conda_base=${3:-}
[[ -n $action && -n $target ]] || usage

case $action in
    create)
        if [[ ! $target =~ ^/tmp/cde2-release-verify-[0-9a-f]{32}/envs/cde2-wsl$ ]]; then
            printf 'Refusing non-release verification Conda prefix: %s\n' "$target" >&2
            exit 64
        fi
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
        if [[ -z $conda_base || ! -f "$conda_base/etc/profile.d/conda.sh" ]]; then
            printf 'A discoverable WSL Conda base is required for unpacked release verification.\n' >&2
            exit 69
        fi
        # shellcheck disable=SC1090
        source "$conda_base/etc/profile.d/conda.sh"
        conda create --yes --prefix "$target" --file ./config/environments/conda-lock-linux-64.txt
        ;;
    cleanup)
        if [[ ! $target =~ ^/tmp/cde2-release-verify-[0-9a-f]{32}$ ]]; then
            printf 'Refusing non-release verification cleanup target: %s\n' "$target" >&2
            exit 64
        fi
        resolved=$(realpath -m -- "$target")
        [[ $resolved == "$target" && $resolved != /tmp && $resolved != / ]] || {
            printf 'Refusing unsafe release verification cleanup target: %s\n' "$resolved" >&2
            exit 64
        }
        rm -rf -- "$resolved"
        ;;
    *) usage ;;
esac
