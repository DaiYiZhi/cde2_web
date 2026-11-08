"""Derived storage never changes adopted identity or trusts an unverified copy."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time

import pytest

from cde2.streams import rail_cache
from cde2.streams.rail_table import RailTable
from tests.unit.test_orbital_p4 import fixture


@pytest.fixture(autouse=True)
def isolated_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("CDE2_APP_ROOT", str(tmp_path/"application"))
    monkeypatch.setenv("CDE2_DATA_ROOT", str(tmp_path/"authority with spaces 星历"))


def setup(tmp_path):
    source = fixture(tmp_path/"authority with spaces 星历"/"rail.trk")
    with_table = RailTable(source)
    expected = with_table.descriptor.to_dict()
    with_table.close()
    return source, expected, tmp_path/"derived copies 缓存"


def test_miss_hit_same_open_descriptor_and_reverse_endpoint_values(tmp_path):
    source, expected, root = setup(tmp_path)
    original = RailTable(source)
    before = source.read_bytes(), source.stat().st_mtime_ns
    for created in (True, False):
        table = rail_cache.cached_rail(source, expected, root)
        try:
            assert table.cache_info["created"] is created
            assert table.cache_info["source_bytes_read"] == (len(before[0]) if created else 0)
            assert table.descriptor.to_dict() == expected and table.path == source
            assert table.file_stat == table._stat_key(os.fstat(table._file.fileno()))
            assert table.authority_stat == table._stat_key(source.stat())
            assert not table.storage_path.stat().st_mode & 0o222
            for t in (17., 0., 10., 1.25, 9.999999, 10.000001, 17.):
                assert table.sample(t) == original.sample(t)
        finally:
            table.close()
    original.close()
    assert (source.read_bytes(), source.stat().st_mtime_ns) == before


def test_corruption_missing_copy_and_binding_do_not_bypass_validation(tmp_path):
    source, expected, root = setup(tmp_path)
    table = rail_cache.cached_rail(source, expected, root)
    target = table.storage_path
    table.close()
    for defect in ("content", "missing", "binding"):
        if defect == "content":
            target.chmod(0o600)
            with target.open("r+b") as stream:
                stream.seek(-8, 2)
                stream.write(b"\xff"*8)
        elif defect == "missing":
            target.unlink()
        else:
            target.with_name("binding.json").write_text("{}")
        table = rail_cache.cached_rail(source, expected, root)
        assert table.cache_info["created"] and table.storage_path.read_bytes() == source.read_bytes()
        table.close()


def test_authority_replacement_rejects_old_descriptor_without_losing_old_copy(tmp_path):
    source, expected, root = setup(tmp_path)
    table = rail_cache.cached_rail(source, expected, root)
    target, old = table.storage_path, table.storage_path.read_bytes()
    table.close()
    replacement = fixture(tmp_path/"replacement", scale=2.)
    os.replace(replacement, source)
    with pytest.raises(ValueError, match="identity mismatch"):
        rail_cache.cached_rail(source, expected, root)
    assert target.read_bytes() == old and not list(target.parent.glob("*.part"))
    latest = RailTable(source)
    table = rail_cache.cached_rail(source, latest.descriptor.to_dict(), root)
    assert table.cache_info["created"] and table.sample(10) == latest.sample(10)
    table.close()
    latest.close()


def test_source_change_during_copy_never_promotes(tmp_path, monkeypatch):
    source, expected, root = setup(tmp_path)
    copy = rail_cache.shutil.copyfileobj
    def mutate(reader, writer, **kwargs):
        copy(reader, writer, **kwargs)
        fixture(source, scale=2.)
    monkeypatch.setattr(rail_cache.shutil, "copyfileobj", mutate)
    with pytest.raises(ValueError, match="Authoritative Rail changed"):
        rail_cache.cached_rail(source, expected, root)
    assert not list(root.rglob("rail.trk")) and not list(root.rglob("*.part"))


def test_concurrent_creation_and_interrupted_partial_are_bounded(tmp_path, monkeypatch):
    source, expected, root = setup(tmp_path)
    count = []
    copy = rail_cache.shutil.copyfileobj
    def slow_copy(*args, **kwargs):
        count.append(1)
        time.sleep(.03)
        return copy(*args, **kwargs)
    monkeypatch.setattr(rail_cache.shutil, "copyfileobj", slow_copy)
    def load(_):
        table = rail_cache.cached_rail(source, expected, root)
        result = table.descriptor.to_dict()
        table.close()
        return result
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(load, range(4))) == [expected]*4
    assert len(count) == 1
    target = next(root.rglob("rail.trk"))
    partial = target.with_name("rail-interrupted.part")
    partial.write_bytes(b"partial")
    load(0)
    assert not partial.exists() and len(list(root.rglob("rail.trk"))) == 1


def test_symlinks_and_lock_timeout_cannot_replace_authority(tmp_path):
    import fcntl
    source, expected, root = setup(tmp_path)
    table = rail_cache.cached_rail(source, expected, root)
    target = table.storage_path
    table.close()
    with target.with_name("lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(TimeoutError):
            rail_cache.cached_rail(source, expected, root, lock_timeout=.01)
    target.unlink()
    target.symlink_to(source)
    before = source.read_bytes()
    with pytest.raises(ValueError, match="symlink"):
        rail_cache.cached_rail(source, expected, root)
    assert source.read_bytes() == before


def test_prediction_cache_detects_both_source_and_derived_file_changes(tmp_path, monkeypatch):
    from cde2.maneuvers.preview import PredictionCache
    source, expected, root = setup(tmp_path)
    monkeypatch.setattr(rail_cache, "prediction_rail", lambda path, expected: rail_cache.cached_rail(path, expected, root))
    snapshot = {"rail": {"path": str(source), "descriptor": expected, "softening": 0}}
    cache = PredictionCache()
    try:
        first = cache.rail(snapshot)
        assert cache.rail(snapshot) is first
        first.storage_path.chmod(0o600)
        second = cache.rail(snapshot)
        assert second is not first
        assert not second.storage_path.stat().st_mode & 0o222
        fixture(source, scale=2.)
        with pytest.raises(ValueError, match="identity mismatch"):
            cache.rail(snapshot)
    finally:
        cache.close()


def test_small_native_and_disabled_inputs_keep_original_storage(tmp_path, monkeypatch):
    source, expected, root = setup(tmp_path)
    monkeypatch.setenv("CDE2_RAIL_CACHE_ROOT", str(root))
    for disabled in ("0", "1"):
        monkeypatch.setenv("CDE2_PREDICTION_RAIL_CACHE", disabled)
        table = rail_cache.prediction_rail(source, expected)
        assert not hasattr(table, "authority_stat") and table.path == source
        table.close()
    assert not root.exists()


def test_application_and_authority_roots_are_rejected(tmp_path):
    source, expected, _ = setup(tmp_path)
    for root in (tmp_path/"application/cache", source.parent/"cache"):
        with pytest.raises(ValueError, match="outside application"):
            rail_cache.cached_rail(source, expected, root)


def test_large_windows_rail_requires_explicit_opt_in(tmp_path, monkeypatch):
    source, expected, root = setup(tmp_path)
    monkeypatch.setattr(rail_cache, "MIN_BYTES", 0)
    monkeypatch.setattr(rail_cache, "windows_volume", lambda p: p == source.resolve())
    monkeypatch.setenv("CDE2_RAIL_CACHE_ROOT", str(root))
    for setting in (None, "0", "invalid", "1", "0"):
        if setting is None:
            monkeypatch.delenv("CDE2_PREDICTION_RAIL_CACHE", raising=False)
        else:
            monkeypatch.setenv("CDE2_PREDICTION_RAIL_CACHE", setting)
        table = rail_cache.prediction_rail(source, expected)
        assert hasattr(table, "authority_stat") is (setting == "1")
        assert table.descriptor.to_dict() == expected and table.path == source
        table.close()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
