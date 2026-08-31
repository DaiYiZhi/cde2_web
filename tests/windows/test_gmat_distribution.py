#!/usr/bin/env python3
"""Offline security and reproducibility tests for the GMAT worker distribution."""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from tools.gmat import download_gmat, gmat_worker
from tests._support import REPO_ROOT


ROOT = REPO_ROOT


def make_gmat_runtime(root: Path) -> Path:
    bin_dir = root / "bin"
    binding_dir = bin_dir / "gmatpy" / "_py311"
    api_dir = root / "api"
    binding_dir.mkdir(parents=True)
    api_dir.mkdir(parents=True)
    for relative in (
        "GMAT.exe",
        "GmatConsole.exe",
        "gmat_startup_file.txt",
        "libGmatBase.dll",
        "libGmatUtil.dll",
    ):
        (bin_dir / relative).write_bytes(b"fixture")
    (binding_dir / "_gmat_py.pyd").write_bytes(b"fixture")
    (api_dir / "BuildApiStartupFile.py").write_text(
        "from pathlib import Path\n"
        "root = Path(__file__).resolve().parents[1]\n"
        "(root / 'bin/api_startup_file.txt').write_text(\n"
        "    'ROOT_PATH = ' + root.as_posix() + '/\\n', encoding='utf-8'\n"
        ")\n",
        encoding="utf-8",
    )
    return root


def zip_tree(source: Path, archive: Path, *, wrapper: str = "") -> None:
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                relative = path.relative_to(source).as_posix()
                name = f"{wrapper.strip('/')}/{relative}" if wrapper else relative
                bundle.write(path, name)


class FakeResponse(io.BytesIO):
    def __init__(self, value: bytes, *, status: int, headers: dict[str, str] | None = None) -> None:
        super().__init__(value)
        self.status = status
        self.headers = headers or {}


class GmatManifestTests(unittest.TestCase):
    def test_repository_manifest_pins_verified_official_archive(self) -> None:
        manifest = download_gmat.load_manifest()
        self.assertEqual(manifest.version, "R2026a")
        self.assertIn("downloads.sourceforge.net/project/gmat/GMAT/GMAT-R2026a", manifest.url)
        self.assertEqual(manifest.expected_bytes, 403_517_137)
        self.assertEqual(
            manifest.sha256,
            "f7b00bdeb51e75f5f0a93380a97109f0505e75396f69a43cd5583c21f5fed9fc",
        )
        self.assertTrue(manifest.remote_integrity_configured)

        content = b"verified-remote-fixture"
        configured = download_gmat.ReleaseManifest(
            version=manifest.version,
            archive_name="fixture.zip",
            url="https://example.invalid/fixture.zip",
            expected_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            required_files=manifest.required_files,
        )
        with tempfile.TemporaryDirectory() as temporary:
            archive = download_gmat.download_verified(
                configured,
                Path(temporary),
                opener=lambda _request, _timeout: FakeResponse(content, status=200),
                sleeper=lambda _delay: None,
            )
            self.assertEqual(archive.read_bytes(), content)

    def test_verified_download_resumes_and_retries_without_exceeding_three_attempts(self) -> None:
        content = b"0123456789abcdefghijklmnopqrstuvwxyz"
        manifest = download_gmat.ReleaseManifest(
            version="R2026a",
            archive_name="gmat.zip",
            url="https://example.invalid/gmat.zip",
            expected_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            required_files=("bin/GMAT.exe",),
        )
        calls: list[str | None] = []

        def opener(request, timeout):
            del timeout
            calls.append(request.get_header("Range"))
            if len(calls) == 1:
                raise urllib.error.URLError("transient")
            return FakeResponse(
                content[5:],
                status=206,
                headers={"Content-Range": f"bytes 5-{len(content) - 1}/{len(content)}"},
            )

        with tempfile.TemporaryDirectory() as temporary:
            downloads = Path(temporary)
            (downloads / "gmat.zip.part").write_bytes(content[:5])
            archive = download_gmat.download_verified(
                manifest,
                downloads,
                opener=opener,
                sleeper=lambda _delay: None,
            )
            self.assertEqual(archive.read_bytes(), content)
            self.assertEqual(calls, ["bytes=5-", "bytes=5-"])
            self.assertFalse((downloads / "gmat.zip.part").exists())

    def test_verified_download_fails_closed_on_checksum_mismatch(self) -> None:
        expected = b"expected"
        wrong = b"wrong!!!"
        manifest = download_gmat.ReleaseManifest(
            version="R2026a",
            archive_name="gmat.zip",
            url="https://example.invalid/gmat.zip",
            expected_bytes=len(expected),
            sha256=hashlib.sha256(expected).hexdigest(),
            required_files=("bin/GMAT.exe",),
        )
        with tempfile.TemporaryDirectory() as temporary:
            downloads = Path(temporary)
            with self.assertRaisesRegex(download_gmat.GmatInstallError, "SHA-256 mismatch"):
                download_gmat.download_verified(
                    manifest,
                    downloads,
                    opener=lambda _request, _timeout: FakeResponse(wrong, status=200),
                    sleeper=lambda _delay: None,
                )
            self.assertFalse((downloads / "gmat.zip").exists())

    def test_artifact_size_mismatch_is_rejected_before_use(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "gmat.zip"
            archive.write_bytes(b"too-short")
            with self.assertRaisesRegex(download_gmat.GmatInstallError, "size mismatch"):
                download_gmat.verify_artifact(
                    archive,
                    expected_bytes=999,
                    expected_sha256=hashlib.sha256(b"too-short").hexdigest(),
                )


class GmatExtractionTests(unittest.TestCase):
    def test_safe_extract_rejects_parent_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "malicious.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../escaped.txt", "no")
            with self.assertRaisesRegex(download_gmat.GmatInstallError, "unsafe path"):
                download_gmat.safe_extract_zip(archive, root / "extract")
            self.assertFalse((root / "escaped.txt").exists())

    def test_safe_extract_rejects_symbolic_links(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "link.zip"
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr(info, "target")
            with self.assertRaisesRegex(download_gmat.GmatInstallError, "links and special files"):
                download_gmat.safe_extract_zip(archive, root / "extract")

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "startup builder requires the supported Python 3.11")
    def test_local_zip_installs_from_staging_and_promotes_complete_runtime(self) -> None:
        manifest = download_gmat.load_manifest()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_gmat_runtime(root / "source")
            archive = root / "gmat.zip"
            zip_tree(source, archive, wrapper="GMAT-R2026a")
            installed = download_gmat.install_from_source(
                archive,
                root / "installed" / "R2026a",
                manifest,
                python_executable=Path(sys.executable),
                probe_binding=False,
            )
            self.assertTrue((installed / "bin/GMAT.exe").is_file())
            startup = (installed / "bin/api_startup_file.txt").read_text(encoding="utf-8")
            self.assertIn(installed.resolve().as_posix(), startup.replace("\\", "/"))
            metadata = json.loads((installed / "cde2-install-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["sourceSha256"], download_gmat.file_identity(archive).sha256)
            self.assertFalse(any(path.name.startswith(".R2026a.install-") for path in installed.parent.iterdir()))

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "startup builder requires the supported Python 3.11")
    def test_local_directory_uses_the_same_staged_validation_path(self) -> None:
        manifest = download_gmat.load_manifest()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_gmat_runtime(root / "source")
            installed = download_gmat.install_from_source(
                source,
                root / "installed" / "R2026a",
                manifest,
                python_executable=Path(sys.executable),
                probe_binding=False,
            )
            metadata = json.loads((installed / "cde2-install-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["sourceKind"], "directory")
            self.assertEqual(metadata["sourceSha256"], download_gmat.directory_identity(source).sha256)

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "startup builder requires the supported Python 3.11")
    def test_existing_managed_runtime_does_not_require_the_original_import_source(self) -> None:
        manifest = download_gmat.load_manifest()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            installed = make_gmat_runtime(root / "installed" / "R2026a")
            download_gmat.validate_runtime(
                installed,
                manifest,
                python_executable=Path(sys.executable),
                regenerate_startup=True,
            )
            missing_source = root / "source moved after import" / "GMAT R2026a.zip"
            reused = download_gmat.install_from_source(
                missing_source,
                installed,
                manifest,
                python_executable=Path(sys.executable),
                probe_binding=False,
            )
            self.assertEqual(reused, installed.resolve())

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "startup builder requires the supported Python 3.11")
    def test_failed_forced_replacement_preserves_existing_runtime(self) -> None:
        manifest = download_gmat.load_manifest()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            installed = make_gmat_runtime(root / "installed")
            download_gmat.validate_runtime(
                installed,
                manifest,
                python_executable=Path(sys.executable),
                regenerate_startup=True,
            )
            invalid = root / "invalid"
            invalid.mkdir()
            (invalid / "not-gmat.txt").write_text("invalid", encoding="utf-8")
            with self.assertRaises(download_gmat.GmatInstallError):
                download_gmat.install_from_source(
                    invalid,
                    installed,
                    manifest,
                    force=True,
                    python_executable=Path(sys.executable),
                )
            self.assertTrue((installed / "bin/GMAT.exe").is_file())


class WorkerPayloadTests(unittest.TestCase):
    def test_payload_is_content_addressed_readonly_and_tamper_evident(self) -> None:
        source_digest = "a" * 64
        with tempfile.TemporaryDirectory() as temporary:
            workers = Path(temporary) / "workers"
            worker = gmat_worker.build_worker_payload(
                ROOT,
                workers,
                source_digest=source_digest,
                gmat_dir=Path(temporary) / "gmat" / "R2026a",
                environment_prefix=Path(temporary) / "envs" / "gmat-worker",
                python_executable=Path(temporary) / "envs" / "gmat-worker" / "python.exe",
                source_revision="deadbeef",
            )
            try:
                self.assertEqual(worker.name, source_digest)
                manifest = gmat_worker.verify_worker_payload(worker, expected_source_digest=source_digest)
                self.assertEqual(manifest["sourceDigest"], source_digest)
                self.assertEqual(manifest["release"]["gmat"], "R2026a")
                self.assertEqual(manifest["runtime"]["environmentPrefix"], str((Path(temporary) / "envs/gmat-worker").resolve()))
                payload_file = worker / "src" / "cde2" / "gmat_bridge" / "future.py"
                if os.name != "nt":
                    self.assertEqual(payload_file.stat().st_mode & stat.S_IWUSR, 0)
                payload_file.chmod(stat.S_IREAD | stat.S_IWRITE)
                payload_file.write_text("tampered\n", encoding="utf-8")
                with self.assertRaisesRegex(gmat_worker.WorkerPayloadError, "integrity verification"):
                    gmat_worker.verify_worker_payload(worker, expected_source_digest=source_digest)
            finally:
                gmat_worker._remove_readonly_tree(worker)

    def test_worker_manifest_directory_must_match_authoritative_source_digest(self) -> None:
        source_digest = "b" * 64
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            worker = gmat_worker.build_worker_payload(
                ROOT,
                root,
                source_digest=source_digest,
                gmat_dir=root / "gmat",
                environment_prefix=root / "env",
                python_executable=root / "env/python.exe",
                source_revision="deadbeef",
            )
            moved = root / ("c" * 64)
            worker.rename(moved)
            try:
                with self.assertRaisesRegex(gmat_worker.WorkerPayloadError, "directory name"):
                    gmat_worker.verify_worker_payload(moved, expected_source_digest=source_digest)
            finally:
                gmat_worker._remove_readonly_tree(moved)

    def test_maneuver_scratch_directory_honors_worker_override(self) -> None:
        from cde2.gmat_bridge import maneuver as gmat_maneuver

        with tempfile.TemporaryDirectory() as temporary:
            original = os.environ.get("CDE2_GMAT_MANEUVER_TEMP_DIR")
            try:
                os.environ["CDE2_GMAT_MANEUVER_TEMP_DIR"] = temporary
                module = importlib.reload(gmat_maneuver)
                self.assertEqual(module.GMAT_MANEUVER_TEMP_DIR, Path(temporary))
            finally:
                if original is None:
                    os.environ.pop("CDE2_GMAT_MANEUVER_TEMP_DIR", None)
                else:
                    os.environ["CDE2_GMAT_MANEUVER_TEMP_DIR"] = original
                importlib.reload(gmat_maneuver)

    def test_powershell_syncs_token_only_over_stdin_and_applies_mode_600(self) -> None:
        wrapper = (ROOT / "tools/gmat/gmat_worker.ps1").read_text(encoding="utf-8")
        helper = (ROOT / "tools/wsl/token-sync.sh").read_text(encoding="utf-8")
        self.assertIn("$TokenText | & $Wsl @Arguments", wrapper)
        self.assertIn("chmod 600", helper)
        self.assertIn("stat -c '%a'", helper)
        self.assertIn("X-CDE2-GMAT-Token", wrapper)
        self.assertNotIn('"--token", $TokenText', wrapper)
        self.assertNotIn("$Endpoint?token=", wrapper)

    def test_powershell_uses_portable_wsl_defaults_and_locked_existing_environment(self) -> None:
        wrapper = (ROOT / "tools/gmat/gmat_worker.ps1").read_text(encoding="utf-8")
        self.assertIn("$env:CDE2_WSL_DISTRO", wrapper)
        self.assertIn("$env:CDE2_WSL_USER", wrapper)
        self.assertNotIn('[string]$Distro = "Debian"', wrapper)
        self.assertNotIn('[string]$WslUser = "codexdev"', wrapper)
        self.assertNotIn('"env", "update"', wrapper)
        self.assertIn("conda-lock-win-64.txt", wrapper)
        self.assertIn('create --prefix "{1}" --file "{2}"', wrapper)
        self.assertIn('Join-Path $env:ProgramData "anaconda3\\Scripts\\conda.exe"', wrapper)


if __name__ == "__main__":
    unittest.main(verbosity=2)
