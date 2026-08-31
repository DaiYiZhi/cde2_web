from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import stat

from tools.ephemeris import create_solar_system_from_spice as converter
from tools.ephemeris import download_spice_kernels as downloader


ROOT = Path(__file__).resolve().parents[2]


def test_kernel_manifest_is_the_download_authority() -> None:
    manifest_path = ROOT / "third_party" / "ephemeris" / "kernels.manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    catalog = downloader.load_catalog(manifest_path)

    assert payload["schema"] == "cde2.ephemeris-kernels.v1"
    assert payload["policy"]["verifiedKernelRoot"] == "third_party/ephemeris/kernels"
    assert payload["policy"]["partialDownloadsRoot"] == "temp/ephemeris/downloads"
    assert {"de440", "naif0012", "jupiter_moons", "saturn_moons"} <= set(catalog)
    assert "legacy_jup349" not in catalog
    assert "legacy_sat459" not in catalog
    assert catalog["de440s"]["bytes"] == 32726016
    assert catalog["de440s"]["sha256"] == "c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2"
    for key, metadata in catalog.items():
        assert metadata["url"].startswith("https://naif.jpl.nasa.gov/")
        assert isinstance(metadata["bytes"], int), key
        assert len(metadata["sha256"]) == 64, key


def test_active_cli_examples_use_the_ephemeris_temp_layout() -> None:
    jolt_source = (ROOT / "src" / "native" / "jolt_consumer" / "JoltConsumer.cpp").read_text(
        encoding="utf-8"
    )
    scenario_help = (ROOT / "tools" / "scenarios" / "collision_params.txt").read_text(
        encoding="utf-8"
    )

    assert r"data\\rails\\solar_system_de440.trk" in jolt_source
    assert r"temp\\ephemeris\\rails\\solar_system_de440.trk" not in jolt_source
    assert r"temp\\rails\\solar_system_de440.trk" not in jolt_source
    assert "CDE2_TEMP_ROOT" in scenario_help
    assert "CDE2_DATA_ROOT" not in scenario_help


def test_resume_cache_is_validated_before_promotion(tmp_path: Path) -> None:
    cache = tmp_path / "naif0012.tls.part"
    cache.write_text("KPL/LSK\nDELTET = test\n", encoding="utf-8")
    expected = hashlib.sha256(cache.read_bytes()).hexdigest()

    valid, detail = downloader.validate_existing_kernel(
        cache,
        expected_bytes=cache.stat().st_size,
        expected_sha256=expected,
    )
    assert valid, detail

    valid, detail = downloader.validate_existing_kernel(
        cache,
        expected_bytes=cache.stat().st_size,
        expected_sha256="0" * 64,
    )
    assert not valid
    assert "SHA-256 mismatch" in detail


def test_verified_kernel_files_are_read_only_machine_state(tmp_path: Path) -> None:
    kernel = tmp_path / "fixture.bsp"
    kernel.write_bytes(b"DAF/SPK fixture")

    downloader.set_kernel_read_only(kernel)
    assert not kernel.stat().st_mode & stat.S_IWUSR

    downloader.set_kernel_writable(kernel)
    assert kernel.stat().st_mode & stat.S_IWUSR


def test_present_repository_kernels_are_read_only() -> None:
    kernel_root = ROOT / "third_party" / "ephemeris" / "kernels"
    for kernel in kernel_root.rglob("*"):
        if kernel.is_file() and kernel.name != ".gitignore":
            assert not kernel.stat().st_mode & stat.S_IWUSR, kernel


def test_generated_metadata_records_input_hashes(tmp_path: Path) -> None:
    bsp = tmp_path / "fixture.bsp"
    tls = tmp_path / "fixture.tls"
    body_config = tmp_path / "body_constants.json"
    bsp.write_bytes(b"DAF/SPK fixture")
    tls.write_text("KPL/LSK\nDELTET = fixture\n", encoding="utf-8")
    body_config.write_text("{}\n", encoding="utf-8")
    args = argparse.Namespace(
        bsp_paths=[bsp],
        bsp_load_paths=[bsp],
        tls=str(tls),
        body_config=str(body_config),
    )

    metadata = converter.source_metadata(args)

    assert metadata["bsp"] == [converter.portable_path(bsp)]
    assert metadata["input_files"]["bsp"][0]["sha256"] == hashlib.sha256(bsp.read_bytes()).hexdigest()
    assert metadata["input_files"]["tls"]["bytes"] == tls.stat().st_size
    assert metadata["input_files"]["body_config"]["path"] == converter.portable_path(body_config)
