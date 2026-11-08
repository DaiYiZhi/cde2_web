"""Experimental verified copies of Windows-volume Rails for Linux predictions.

The adopted source and its descriptor remain authoritative. A cached name is
never evidence: every returned copy is fully validated on its mapping handle.
The paired browser experiment failed its frozen non-target guards: opt-in only.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

from .rail_table import RailTable

MIN_BYTES = 32 * 1024 * 1024


def windows_volume(path: Path) -> bool:
    """Discover the containing WSL mount, including nonstandard mount roots."""
    best, windows = -1, False
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        mount = left.split()[4]
        for encoded, decoded in (("\\040", " "), ("\\011", "\t"), ("\\134", "\\")):
            mount = mount.replace(encoded, decoded)
        if path.is_relative_to(mount) and len(mount) > best:
            best = len(mount)
            windows = right.split()[0] == "drvfs" or (right.split()[0] == "9p" and "aname=drvfs" in right)
    return windows


def _unchanged(source, path, before):
    if RailTable._stat_key(os.fstat(source.fileno())) != before or RailTable._stat_key(path.stat()) != before:
        raise ValueError("Authoritative Rail changed during derived-cache validation")


def cached_rail(path: Path, expected: dict, root: Path, *, lock_timeout=5.) -> RailTable:
    """One current file per authority; serialize creation and repair across workers.

    On a miss the source is copied once, then the complete staged copy is checked
    before atomic promotion. On a hit source inode/size/mtime/ctime must still
    match the prior verified binding. Source replacement always revalidates it.
    """
    import fcntl
    path = Path(path).absolute()
    root = Path(root).expanduser()
    if not root.is_absolute() or root != root.resolve():
        raise ValueError("Rail cache root must be an absolute path without symlinks")
    from cde2.runtime.paths import runtime_paths
    paths = runtime_paths()
    if root.is_relative_to(paths.app_root) or root == paths.data_root or root.is_relative_to(paths.data_root):
        raise ValueError("Rail cache must be outside application and authoritative data roots")
    root.mkdir(parents=True, exist_ok=True)
    if windows_volume(root):
        raise ValueError("Rail cache requires a Linux native filesystem")
    directory = root/hashlib.sha256(os.fsencode(path)).hexdigest()
    directory.mkdir(exist_ok=True)
    if directory.is_symlink():
        raise ValueError("Rail cache directory cannot be a symlink")
    target, binding = directory/"rail.trk", directory/"binding.json"
    lock_fd = os.open(directory/"lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "rb") as lock:
        deadline = time.monotonic()+lock_timeout
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for derived Rail cache")
                time.sleep(.01)
        if target.is_symlink() or binding.is_symlink():
            raise ValueError("Rail cache files cannot be symlinks")
        # Only this cache's interrupted temporary files, under its held lock.
        for partial in directory.glob("rail-*.part"):
            partial.unlink()
        table = None
        with path.open("rb") as source:
            before = RailTable._stat_key(os.fstat(source.fileno()))
            manifest = {"schema": "cde2.derived-rail.v1", "source_stat": list(before), "descriptor": expected}
            try:
                matches = json.loads(binding.read_text()) == manifest and not target.stat().st_mode & 0o222
            except (OSError, ValueError):
                matches = False
            if matches:
                try:
                    table = RailTable(target, expected=expected, verify_all=True)
                except (OSError, ValueError):
                    pass  # Rebuild a missing/corrupt copy from authority.
            created = table is None
            stage = None
            try:
                if created:
                    fd, name = tempfile.mkstemp(prefix="rail-", suffix=".part", dir=directory)
                    stage = Path(name)
                    with os.fdopen(fd, "wb") as destination:
                        shutil.copyfileobj(source, destination, length=1024*1024)
                        destination.flush()
                        os.fsync(destination.fileno())
                    _unchanged(source, path, before)
                    stage.chmod(0o444)
                    validated = RailTable(stage, expected=expected, verify_all=True)
                    validated.close()
                    _unchanged(source, path, before)
                    os.replace(stage, target)
                    stage = None
                    # Validate and map the very same final open handle. No
                    # reopen by native code, and no trust in filename or stat.
                    table = RailTable(target, expected=expected, verify_all=True)
                _unchanged(source, path, before)
                assert table is not None
                if table._stat_key(target.stat()) != table.file_stat:
                    raise ValueError("Derived Rail replaced during validation")
                if created:
                    fd, name = tempfile.mkstemp(prefix="rail-", suffix=".part", dir=directory)
                    stage = Path(name)
                    with os.fdopen(fd, "w") as output:
                        json.dump(manifest, output, sort_keys=True, allow_nan=False)
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(stage, binding)
                    stage = None
                table.storage_path = target
                table.path, table.authority_stat = path, before
                table.cache_info = {"created": created, "source_bytes_read": before[2] if created else 0,
                                    "validated_copy_bytes": before[2]*(2 if created else 1)}
                return table
            except BaseException:
                if table is not None:
                    table.close()
                raise
            finally:
                if stage is not None:
                    stage.unlink(missing_ok=True)


def prediction_rail(path: Path, expected: dict | None) -> RailTable:
    """Only explicit opt-in caches large DrvFS Rails; preserve the default path."""
    if (sys.platform != "linux" or not expected or expected.get("format") != "CDE2TRK2"
            or os.environ.get("CDE2_PREDICTION_RAIL_CACHE", "0") != "1"
            or path.stat().st_size < MIN_BYTES or not windows_volume(path.resolve())):
        return RailTable(path, expected=expected)
    from cde2.runtime.paths import runtime_paths
    root = Path(os.environ.get("CDE2_RAIL_CACHE_ROOT") or runtime_paths().state_root/"cache/rails")
    try:
        return cached_rail(path, expected, root)
    except OSError:
        # Storage/lock availability cannot make an otherwise valid Rail unusable.
        # Identity or source-change errors are ValueError and never hidden here.
        return RailTable(path, expected=expected)
