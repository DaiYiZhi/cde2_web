from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tools.build import dev, source_digest
from tools.release import package_source


def _release_snapshot(root: Path, content: bytes = b"trusted-code\n") -> tuple[Path, dict[str, object]]:
    item = package_source.PayloadFile("src/cde2/runtime.py", 0o644, content)
    source = root / item.path
    source.parent.mkdir(parents=True)
    source.write_bytes(item.data)
    release = package_source.build_release_manifest(
        package_source.GitIdentity("v1.2.3", "a" * 40, 1_700_000_000),
        [item],
    )
    (root / "CDE2_RELEASE.json").write_text(
        json.dumps(release),
        encoding="utf-8",
    )
    return source, source_digest.source_identity(root, include_files=True)


def test_sync_reuses_source_snapshot_and_still_repairs_shadow_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    source, snapshot = _release_snapshot(source_root)
    state_root = tmp_path / "state"
    original_sha256 = dev._sha256

    def reject_source_rehash(path: Path) -> str:
        if path.resolve().is_relative_to(source_root.resolve()):
            raise AssertionError(f"sync reopened authoritative source bytes: {path}")
        return original_sha256(path)

    monkeypatch.setattr(dev, "_sha256", reject_source_rehash)
    monkeypatch.setattr(
        dev,
        "_portable_source_identity",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("sync recomputed a supplied source snapshot")
        ),
    )

    workspace = dev.sync_wsl_workspace(
        source_root,
        state_root,
        source_revision="release-snapshot",
        source_identity=snapshot,
        _lock_held=True,
    )
    destination = workspace / "src" / "cde2" / "runtime.py"
    assert destination.read_bytes() == source.read_bytes()
    assert dev._synchronized_source_identity(source_root, workspace, snapshot)["contentDigest"] == snapshot[
        "contentDigest"
    ]

    original_stat = destination.stat()
    destination.write_bytes(b"X" * original_stat.st_size)
    os.utime(destination, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    dev.sync_wsl_workspace(
        source_root,
        state_root,
        source_revision="release-snapshot",
        source_identity=snapshot,
        _lock_held=True,
    )
    assert destination.read_bytes() == source.read_bytes()


def test_sync_rejects_a_file_set_change_after_snapshot(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    _source, snapshot = _release_snapshot(source_root)
    added = source_root / "src" / "cde2" / "added.py"
    added.write_text("VALUE = 1\n", encoding="utf-8")

    with pytest.raises(dev.DevError, match="file set changed"):
        dev.sync_wsl_workspace(
            source_root,
            tmp_path / "state",
            source_revision="release-snapshot",
            source_identity=snapshot,
            _lock_held=True,
        )


def test_snapshot_reuse_rejects_records_that_do_not_match_the_digest(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    _source, snapshot = _release_snapshot(source_root)
    records = snapshot["files"]
    assert isinstance(records, list)
    assert isinstance(records[0], dict)
    records[0]["sha256"] = "b" * 64

    with pytest.raises(dev.DevError, match="records do not match"):
        dev._portable_identity_from_snapshot(source_root, snapshot)
