#!/usr/bin/env python3
"""Download the local NAIF/SPICE kernels used by CDE2 conversion scripts."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request
from urllib.request import urlopen

from cde2.runtime.paths import runtime_paths

PATHS = runtime_paths()
DEFAULT_DIR = PATHS.ephemeris_root / "kernels"
DEFAULT_CACHE_DIR = PATHS.temp_root / "ephemeris" / "downloads"
DEFAULT_MANIFEST = PATHS.ephemeris_root / "kernels.manifest.json"
USER_AGENT = "cde2-web-spice-downloader/1.0"

DESCRIPTIONS = {
    "de440": "JPL DE440 planetary SPK kernel",
    "de440s": "short DE440 planetary SPK compatibility kernel",
    "naif0012": "NAIF leap-seconds kernel",
    "mars_moons": "Mars satellite SPK kernel (Phobos and Deimos)",
    "jupiter_moons": "Jupiter major-satellite SPK kernel",
    "saturn_moons": "Saturn major-satellite SPK kernel",
    "pluto_moons": "Pluto-system satellite SPK kernel",
    "asteroids_300": "300-asteroid SPK kernel",
}


def _safe_relative_filename(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeError("ephemeris manifest entry has no filename")
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts or len(candidate.parts) != 1:
        raise RuntimeError(f"ephemeris download filename must be a single relative name: {value!r}")
    return candidate.as_posix()


def load_catalog(path: Path) -> dict[str, dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read ephemeris kernel manifest {path}: {exc}") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "cde2.ephemeris-kernels.v1"
        or not isinstance(payload.get("kernels"), list)
    ):
        raise RuntimeError(f"unsupported ephemeris kernel manifest: {path}")
    catalog: dict[str, dict[str, Any]] = {}
    for raw in payload["kernels"]:
        if not isinstance(raw, dict):
            raise RuntimeError(f"invalid ephemeris kernel manifest entry: {path}")
        key = raw.get("key")
        role = raw.get("role")
        url = raw.get("url")
        if not isinstance(key, str) or not key or key in catalog:
            raise RuntimeError(f"invalid or duplicate ephemeris kernel key: {key!r}")
        # Legacy local bytes have deliberately unverified source URLs and are
        # inventory-only; they must never become downloader choices.
        if role == "legacy-unselected":
            continue
        if not isinstance(url, str) or not url.startswith("https://naif.jpl.nasa.gov/"):
            raise RuntimeError(f"downloadable ephemeris kernel has an invalid NAIF URL: {key}")
        expected_bytes = raw.get("bytes")
        expected_sha256 = raw.get("sha256")
        if not isinstance(expected_bytes, int) or expected_bytes <= 0:
            raise RuntimeError(f"ephemeris kernel has an invalid byte count: {key}")
        if (
            not isinstance(expected_sha256, str)
            or len(expected_sha256) != 64
            or any(character not in "0123456789abcdef" for character in expected_sha256)
        ):
            raise RuntimeError(f"ephemeris kernel has an invalid SHA-256: {key}")
        catalog[key] = {
            "filename": _safe_relative_filename(raw.get("filename")),
            "url": url,
            "description": DESCRIPTIONS.get(key, key),
            "bytes": expected_bytes,
            "sha256": expected_sha256,
            "role": role,
        }
    if not catalog:
        raise RuntimeError(f"ephemeris kernel manifest contains no downloadable entries: {path}")
    return catalog


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def set_kernel_writable(path: Path) -> None:
    """Allow a verified raw file to be replaced by an explicit refresh."""

    if not path.exists():
        return
    path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR)


def set_kernel_read_only(path: Path) -> None:
    """Make promoted upstream bytes read-only machine state."""

    mode = stat.S_IMODE(path.stat().st_mode)
    path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    if path.stat().st_mode & stat.S_IWUSR:
        raise RuntimeError(f"could not make verified ephemeris kernel read-only: {path}")


def validate_existing_kernel(
    path: Path,
    *,
    expected_bytes: int | None = None,
    expected_sha256: str | None = None,
) -> tuple[bool, str]:
    if not path.exists():
        return False, "missing"

    if expected_bytes is not None and path.stat().st_size != expected_bytes:
        return False, f"size mismatch: got {path.stat().st_size}, expected {expected_bytes}"
    if expected_sha256 is not None:
        actual_sha256 = sha256_file(path)
        if actual_sha256 != expected_sha256:
            return False, f"SHA-256 mismatch: got {actual_sha256}, expected {expected_sha256}"

    lower_name = path.name.lower()
    if lower_name.endswith(".bsp") or lower_name.endswith(".bsp.part"):
        code = r"""
import json
import sys

try:
    import spiceypy as spice
except Exception as exc:
    print(json.dumps({"status": "skipped", "detail": f"spiceypy unavailable: {exc}"}))
    raise SystemExit(0)

try:
    object_ids = sorted(int(item) for item in spice.spkobj(sys.argv[1]))
    print(json.dumps({"status": "ok", "object_ids": object_ids}))
except Exception as exc:
    print(json.dumps({"status": "error", "detail": str(exc)}))
finally:
    try:
        spice.kclear()
    except Exception:
        pass
"""
        result = subprocess.run(
            [sys.executable, "-c", code, str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            packet = json.loads(result.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            detail = result.stderr.strip() or result.stdout.strip() or f"validator exited with code {result.returncode}"
            return False, f"SPK validation failed: {detail}"
        if packet.get("status") == "skipped":
            return True, str(packet.get("detail", "spiceypy unavailable; skipped SPK validation"))
        if packet.get("status") != "ok":
            return False, f"SPK directory unreadable: {packet.get('detail', 'unknown error')}"
        object_ids = list(packet.get("object_ids", []))
        if not object_ids:
            return False, "SPK contains no objects"
        preview = ", ".join(str(item) for item in object_ids[:12])
        if len(object_ids) > 12:
            preview += ", ..."
        return True, f"{len(object_ids)} SPK objects [{preview}]"

    if lower_name.endswith(".tls") or lower_name.endswith(".tls.part"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            return False, str(exc)
        if "KPL/LSK" not in text or "DELTET" not in text:
            return False, "not a recognizable leap-seconds kernel"
        return True, "leap-seconds kernel"

    return True, "validation not available"


def retry_file_op(description: str, operation: Any, attempts: int = 10, delay: float = 0.25) -> None:
    last_exc: OSError | None = None
    for attempt in range(1, attempts + 1):
        try:
            operation()
            return
        except OSError as exc:
            last_exc = exc
            if attempt == attempts:
                break
            time.sleep(delay)
    raise RuntimeError(
        f"{description} failed. Close any process that may be using the file and retry.\n{last_exc}"
    ) from last_exc


def safe_unlink(path: Path) -> None:
    if path.exists():
        retry_file_op(f"remove {path}", path.unlink)


def safe_replace(source: Path, destination: Path) -> None:
    retry_file_op(f"replace {destination}", lambda: source.replace(destination))


def promote_from_cache(source: Path, destination: Path) -> None:
    """Atomically promote a verified cache file, including across volumes."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        safe_replace(source, destination)
        return
    except RuntimeError as exc:
        cause = exc.__cause__
        if not isinstance(cause, OSError) or cause.errno != errno.EXDEV:
            raise

    stage = destination.with_name(
        f".{destination.name}.{os.getpid()}.{time.time_ns()}.promoting"
    )
    try:
        shutil.copyfile(source, stage)
        with stage.open("ab") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(stage, destination)
        safe_unlink(source)
    finally:
        safe_unlink(stage)


def remote_file_size(url: str, timeout: float) -> int | None:
    request = Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urlopen(request, timeout=timeout) as response:
            header = response.headers.get("Content-Length")
            return int(header) if header else None
    except Exception:
        return None


def parse_content_range(value: str | None) -> int | None:
    if not value:
        return None
    try:
        _unit_range, total = value.split("/", 1)
        return None if total == "*" else int(total)
    except ValueError:
        return None


def download_once(url: str, tmp: Path, timeout: float, expected_size: int | None) -> int | None:
    start = tmp.stat().st_size if tmp.exists() else 0
    headers = {"User-Agent": USER_AGENT}
    if start > 0:
        headers["Range"] = f"bytes={start}-"

    request = Request(url, headers=headers)
    with urlopen(request, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if start > 0 and status != 206:
            print("[spice-download] server did not resume; restarting from byte 0", flush=True)
            safe_unlink(tmp)
            start = 0

        total_header = response.headers.get("Content-Length")
        response_length = int(total_header) if total_header else 0
        content_range_total = parse_content_range(response.headers.get("Content-Range"))
        total = expected_size or content_range_total or (start + response_length if response_length else None)
        mode = "ab" if start > 0 else "wb"
        next_report = int(start * 100 / total) if total else 0

        if start > 0:
            print(f"[spice-download] resuming at {start / (1024 * 1024):.1f} MiB", flush=True)

        with tmp.open(mode) as f:
            current = start
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                current += len(chunk)
                if total:
                    percent = int(current * 100 / total)
                    if percent >= next_report:
                        print(f"[spice-download] {percent:3d}% ({current / (1024 * 1024):.1f} MiB)", flush=True)
                        next_report += 10
                elif current >= next_report:
                    print(f"[spice-download] {current / (1024 * 1024):.1f} MiB", flush=True)
                    next_report += 10 * 1024 * 1024
        return total


def download(
    meta: dict[str, Any],
    destination: Path,
    cache_path: Path,
    force: bool,
    timeout: float,
    retries: int,
    retry_delay: float,
) -> None:
    url = str(meta["url"])
    expected_size = meta.get("bytes")
    expected_sha256 = meta.get("sha256")
    remote_size = remote_file_size(url, timeout)
    if expected_size is not None and remote_size is not None and remote_size != expected_size:
        raise RuntimeError(
            f"upstream size does not match the pinned manifest for {destination.name}: "
            f"got {remote_size}, expected {expected_size}"
        )
    if expected_size is None:
        expected_size = remote_size
    if destination.exists() and not force:
        valid, detail = validate_existing_kernel(
            destination,
            expected_bytes=expected_size,
            expected_sha256=expected_sha256,
        )
        if valid:
            set_kernel_read_only(destination)
            print(f"[spice-download] exists, skipping: {destination} ({detail})", flush=True)
            return
        print(f"[spice-download] existing file failed validation: {destination}", flush=True)
        print(f"[spice-download] {detail}", flush=True)
        set_kernel_writable(destination)
        if expected_size and 0 < destination.stat().st_size < expected_size:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            if not cache_path.exists() or destination.stat().st_size > cache_path.stat().st_size:
                promote_from_cache(destination, cache_path)
                print(f"[spice-download] moved incomplete file to resume cache: {cache_path}", flush=True)
        else:
            safe_unlink(destination)
            print("[spice-download] removed invalid file; re-downloading", flush=True)

    destination.parent.mkdir(parents=True, exist_ok=True)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    if force and cache_path.exists():
        safe_unlink(cache_path)
    if force and destination.exists():
        set_kernel_writable(destination)
        safe_unlink(destination)
    print(f"[spice-download] downloading {url}", flush=True)
    print(f"[spice-download] -> {destination}", flush=True)
    print(f"[spice-download] resume cache: {cache_path}", flush=True)
    if expected_size:
        print(f"[spice-download] expected size: {expected_size / (1024 * 1024):.1f} MiB", flush=True)

    total = expected_size
    cached_size = cache_path.stat().st_size if cache_path.exists() else 0
    if total and cached_size >= total:
        print(f"[spice-download] using complete resume cache: {cache_path}", flush=True)
    else:
        for attempt in range(1, max(1, retries) + 1):
            try:
                total = download_once(url, cache_path, timeout, total)
            except Exception as exc:
                if attempt >= max(1, retries):
                    raise RuntimeError(f"download failed after {attempt} attempt(s): {exc}") from exc
                print(f"[spice-download] attempt {attempt} failed: {exc}", flush=True)
                print(f"[spice-download] retrying in {retry_delay:g}s", flush=True)
                time.sleep(retry_delay)
                continue

            current = cache_path.stat().st_size if cache_path.exists() else 0
            if total and current < total:
                if attempt >= max(1, retries):
                    raise RuntimeError(f"incomplete download for {destination}: got {current} bytes, expected {total}")
                print(
                    f"[spice-download] connection ended early: got {current} bytes, expected {total}",
                    flush=True,
                )
                print(f"[spice-download] retrying in {retry_delay:g}s", flush=True)
                time.sleep(retry_delay)
                continue
            break

    valid, detail = validate_existing_kernel(
        cache_path,
        expected_bytes=expected_size,
        expected_sha256=expected_sha256,
    )
    if not valid:
        raise RuntimeError(f"download cache failed validation and was not promoted: {cache_path}\n{detail}")
    promote_from_cache(cache_path, destination)
    valid, detail = validate_existing_kernel(
        destination,
        expected_bytes=expected_size,
        expected_sha256=expected_sha256,
    )
    if not valid:
        raise RuntimeError(f"promoted kernel failed validation: {destination}\n{detail}")
    set_kernel_read_only(destination)
    print(f"[spice-download] wrote {destination} ({destination.stat().st_size / (1024 * 1024):.1f} MiB)")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download local SPICE kernels for CDE2.")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="Tracked kernel provenance manifest.")
    parser.add_argument("--output-dir", default=str(DEFAULT_DIR), help="Directory for verified raw kernel files.")
    parser.add_argument(
        "--cache-dir",
        default=str(DEFAULT_CACHE_DIR),
        help="Disposable directory for resumable .part downloads.",
    )
    parser.add_argument(
        "--kernel",
        action="append",
        help="Kernel to download. May be repeated. Default: de440 and naif0012.",
    )
    parser.add_argument("--force", action="store_true", help="Re-download existing files.")
    parser.add_argument("--list", action="store_true", help="List known kernels and exit.")
    parser.add_argument("--timeout", type=float, default=60.0, help="Network operation timeout in seconds.")
    parser.add_argument("--retries", type=int, default=20, help="Download retry/resume attempts per kernel.")
    parser.add_argument("--retry-delay", type=float, default=3.0, help="Seconds to wait between retries.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        catalog = load_catalog(Path(args.manifest))
    except RuntimeError as exc:
        print(f"[spice-download] failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
    if args.list:
        for key in sorted(catalog):
            meta = catalog[key]
            print(f"{key}: {meta['filename']} - {meta['description']} (manifest verified)")
            print(f"  {meta['url']}")
        return

    selected = args.kernel or ["de440", "naif0012"]
    output_dir = Path(args.output_dir)
    cache_dir = Path(args.cache_dir)
    try:
        for key in selected:
            if key not in catalog:
                choices = ", ".join(sorted(catalog))
                raise RuntimeError(f"unknown kernel key {key!r}; choose one of: {choices}")
            meta = catalog[key]
            filename = str(meta["filename"])
            download(
                meta,
                output_dir / filename,
                cache_dir / f"{filename}.part",
                args.force,
                args.timeout,
                args.retries,
                args.retry_delay,
            )
    except KeyboardInterrupt:
        print("\n[spice-download] interrupted", file=sys.stderr)
        raise SystemExit(130)
    except (HTTPError, URLError, OSError, RuntimeError) as exc:
        print(f"[spice-download] failed: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
