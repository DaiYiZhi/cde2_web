#!/usr/bin/env bash
set -euo pipefail

decode_argument() {
    local token=${1:?missing encoded runtime argument}
    local encoded
    local value_with_sentinel
    if [[ $token != b* ]]; then
        printf 'Invalid encoded CDE2 runtime argument\n' >&2
        exit 64
    fi
    encoded=${token#b}
    if ! value_with_sentinel="$(printf '%s' "$encoded" | base64 --decode && printf x)"; then
        printf 'Invalid Base64 CDE2 runtime argument\n' >&2
        exit 64
    fi
    DECODED_ARGUMENT=${value_with_sentinel%x}
}

DECODED_ARGUMENT=
decode_argument "${1:?missing action}"
action=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing configuration}"
configuration=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing data root}"
data_root=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing temp root}"
temp_root=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing ephemeris root}"
ephemeris_root=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing state root}"
state_root=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing Conda base}"
conda_base=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing Conda prefix}"
conda_prefix=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing run id}"
run_id=$DECODED_ARGUMENT
shift
decode_argument "${1:?missing runtime digest}"
runtime_digest=$DECODED_ARGUMENT
shift

payload_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
manifest=$payload_root/runtime-manifest.json
python_root=$payload_root/python
frontend_root=$payload_root/frontend
examples_root=$payload_root/examples
jolt_binary=$payload_root/bin/JoltConsumer

if [[ ! -f $manifest || ! -d $python_root || ! -d $frontend_root || ! -x $jolt_binary ]]; then
    printf 'CDE2 runtime payload is incomplete: %s\n' "$payload_root" >&2
    exit 66
fi
if [[ $data_root != /* || $temp_root != /* || $ephemeris_root != /* || $state_root != /* || $state_root == /mnt/* ]]; then
    printf 'CDE2 data/temp/ephemeris/state roots must be absolute WSL paths\n' >&2
    exit 64
fi

if [[ -z $conda_base ]]; then
    conda_command=$(command -v conda || true)
    if [[ -n $conda_command ]]; then
        conda_base=$(conda info --base 2>/dev/null || true)
    fi
fi
if [[ -z $conda_base || ! -f $conda_base/etc/profile.d/conda.sh ]]; then
    printf 'The configured WSL Conda base is unavailable: %s\n' "$conda_base" >&2
    exit 69
fi

# shellcheck disable=SC1090
source "$conda_base/etc/profile.d/conda.sh"
conda_target=${conda_prefix:-cde2-wsl}
if ! conda activate "$conda_target" >/dev/null 2>&1; then
    printf 'The configured CDE2 Conda environment is unavailable: %s\n' "$conda_target" >&2
    exit 69
fi

linux_path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH="$CONDA_PREFIX/bin:$linux_path"
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
export PYTHONPATH="$python_root"
export CDE2_APP_ROOT="$payload_root"
export CDE2_ARTIFACT_ROOT="$payload_root"
export CDE2_STATIC_ROOT="$frontend_root"
export CDE2_EXAMPLES_ROOT="$examples_root"
export CDE2_DATA_ROOT="$data_root"
export CDE2_TEMP_ROOT="$temp_root"
export CDE2_EPHEMERIS_ROOT="$ephemeris_root"
export CDE2_STATE_ROOT="$state_root"
export CDE2_BUILD_CONFIG="$configuration"
export CDE2_RUNTIME_DIGEST="$runtime_digest"
export CDE2_SOURCE_DIGEST="$runtime_digest"
export CDE2_JOLT_EXECUTABLE="$jolt_binary"
export CDE2_FLIGHT_CORE="$python_root/cde2/maneuvers/libcde2_flight_core.so"
export CDE2_SIM_CORE="$python_root/cde2/sim_core/libcde2_sim_core.so"
export NO_PROXY="127.0.0.1,localhost${NO_PROXY:+,$NO_PROXY}"
export no_proxy="127.0.0.1,localhost${no_proxy:+,$no_proxy}"

CDE2_VERIFY_PAYLOAD_ROOT=$payload_root CDE2_VERIFY_RUNTIME_DIGEST=$runtime_digest python -B - <<'PY'
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath

root = Path(os.environ["CDE2_VERIFY_PAYLOAD_ROOT"]).resolve(strict=True)
digest = os.environ["CDE2_VERIFY_RUNTIME_DIGEST"]
manifest_path = root / "runtime-manifest.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if manifest.get("schema") != "cde2.runtime-manifest.v1" or manifest.get("runtimeDigest") != digest:
    raise SystemExit(f"runtime manifest identity mismatch: {manifest_path}")
entries = manifest.get("files")
if not isinstance(entries, list):
    raise SystemExit(f"runtime manifest file list is invalid: {manifest_path}")
expected: dict[str, tuple[int, str]] = {}
for entry in entries:
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
        raise SystemExit(f"runtime manifest entry is invalid: {manifest_path}")
    relative = PurePosixPath(entry["path"])
    if relative.is_absolute() or ".." in relative.parts or "\\" in entry["path"]:
        raise SystemExit(f"runtime manifest contains an unsafe path: {entry['path']}")
    name = relative.as_posix()
    if name in expected:
        raise SystemExit(f"runtime manifest contains a duplicate path: {name}")
    size = entry.get("size")
    file_hash = entry.get("sha256")
    if not isinstance(size, int) or not isinstance(file_hash, str) or len(file_hash) != 64:
        raise SystemExit(f"runtime manifest metadata is invalid: {name}")
    expected[name] = (size, file_hash)

actual: set[str] = set()
for path in root.rglob("*"):
    if path.is_symlink():
        raise SystemExit(f"runtime payload contains a symbolic link: {path}")
    if not path.is_file() or path == manifest_path:
        continue
    name = path.relative_to(root).as_posix()
    actual.add(name)
    metadata = expected.get(name)
    if metadata is None:
        raise SystemExit(f"runtime payload contains an unmanifested file: {name}")
    size, file_hash = metadata
    if path.stat().st_size != size:
        raise SystemExit(f"runtime payload size mismatch: {name}")
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    if hasher.hexdigest() != file_hash:
        raise SystemExit(f"runtime payload checksum mismatch: {name}")
if actual != set(expected):
    raise SystemExit(f"runtime payload has missing manifest entries: {root}")
print(f"[runtime] verified immutable payload: {root}")
PY

mkdir -p -- "$data_root" "$temp_root" "$ephemeris_root/kernels" "$state_root"
cd -- "$payload_root"

case "$action" in
    start)
        arguments=(--start-demo --no-browser)
        if [[ -n $run_id ]]; then
            arguments+=(--run-id "$run_id")
        fi
        exec python -m cde2.operator "${arguments[@]}"
        ;;
    stop)
        arguments=(--stop)
        if [[ -n $run_id ]]; then
            arguments+=(--run-id "$run_id")
        fi
        exec python -m cde2.operator "${arguments[@]}"
        ;;
    doctor)
        python - <<'PY'
from pathlib import Path
import cde2
import rebound
import reboundx

root = Path(__import__('os').environ['CDE2_APP_ROOT']).resolve()
for name, module in (("cde2", cde2), ("rebound", rebound), ("reboundx", reboundx)):
    origin = Path(module.__file__).resolve()
    if not origin.is_relative_to(root / "python"):
        raise SystemExit(f"{name} was imported outside the immutable payload: {origin}")
    print(f"[PASS] {name}: {origin}")
print(f"[PASS] runtime payload: {root}")
PY
        ;;
    *)
        printf 'Unsupported CDE2 runtime action: %s\n' "$action" >&2
        exit 64
        ;;
esac
