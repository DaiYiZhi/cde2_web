#!/usr/bin/env bash
set -euo pipefail

printf '%s\n' \
    '[deprecated] tools/wsl-shell.sh is a compatibility entry only.' \
    'Run .\cde2.ps1 from Windows PowerShell; see docs/windows-wsl-install.md.' >&2

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
workspace=$(cd -- "$script_dir/.." && pwd -P)

if (($# == 0)); then
    printf '%s\n' \
        'An implicit interactive build shell is no longer supported.' \
        'Use cde2.ps1 doctor/build/test/start/stop/package/version, or pass a command here for one-cycle compatibility.' >&2
    exit 64
fi

if ! command -v wslpath >/dev/null 2>&1 || ! command -v powershell.exe >/dev/null 2>&1; then
    printf '%s\n' 'This compatibility entry must run inside WSL with Windows interop enabled.' >&2
    exit 69
fi

workspace_windows=$(wslpath -w -- "$workspace")
distro=${CDE2_WSL_DISTRO:-${WSL_DISTRO_NAME:-}}
wsl_user=${CDE2_WSL_USER:-$(id -un)}

case $1 in
    doctor|build|test|start|stop|package|version)
        entry_windows=$(wslpath -w -- "$workspace/cde2.ps1")
        exec powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass \
            -File "$entry_windows" "$@"
        ;;
    *)
        runner_windows=$(wslpath -w -- "$workspace/tools/wsl-run.ps1")
        exec powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass \
            -File "$runner_windows" \
            -WorkspaceRoot "$workspace_windows" \
            -Distro "$distro" \
            -WslUser "$wsl_user" \
            -DevArguments exec -- "$@"
        ;;
esac
