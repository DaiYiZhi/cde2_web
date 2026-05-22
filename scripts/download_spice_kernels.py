#!/usr/bin/env python3
"""Download the local NAIF/SPICE kernels used by CDE2 conversion scripts."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "data" / "ephemeris"
USER_AGENT = "cde2-web-spice-downloader/1.0"

KERNELS = {
    "de440": {
        "filename": "de440.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440.bsp",
        "description": "JPL DE440 planetary SPK kernel, about 114 MiB",
    },
    "de440s": {
        "filename": "de440s.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp",
        "description": "Short DE440 planetary SPK kernel, about 31 MiB",
    },
    "naif0012": {
        "filename": "naif0012.tls",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/lsk/naif0012.tls",
        "description": "NAIF leap-seconds kernel",
    },
    "mars_moons": {
        "filename": "mar099s.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/mar099s.bsp",
        "description": "Mars satellite SPK kernel, Phobos/Deimos, about 64 MiB",
    },
    "jupiter_moons": {
        "filename": "jup365.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/jup365.bsp",
        "description": "Jupiter major-satellite SPK kernel, Io/Europa/Ganymede/Callisto, about 1.1 GiB",
    },
    "saturn_moons": {
        "filename": "sat441.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/sat441.bsp",
        "description": "Saturn major-satellite SPK kernel, Mimas through Iapetus, about 631 MiB",
    },
    "pluto_moons": {
        "filename": "plu060.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/plu060.bsp",
        "description": "Pluto system satellite SPK kernel, about 129 MiB",
    },
    "asteroids_300": {
        "filename": "codes_300ast_20100725.bsp",
        "url": "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/asteroids/codes_300ast_20100725.bsp",
        "description": "300-asteroid SPK kernel, about 59 MiB",
    },
}


def validate_existing_kernel(path: Path) -> tuple[bool, str]:
    if not path.exists():
        return False, "missing"

    suffix = path.suffix.lower()
    if suffix == ".bsp":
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

    if suffix == ".tls":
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


def download(url: str, destination: Path, force: bool, timeout: float, retries: int, retry_delay: float) -> None:
    expected_size = remote_file_size(url, timeout)
    if destination.exists() and not force:
        valid, detail = validate_existing_kernel(destination)
        if valid:
            print(f"[spice-download] exists, skipping: {destination} ({detail})", flush=True)
            return
        print(f"[spice-download] existing file failed validation: {destination}", flush=True)
        print(f"[spice-download] {detail}", flush=True)
        if expected_size and 0 < destination.stat().st_size < expected_size:
            tmp = destination.with_suffix(destination.suffix + ".part")
            if not tmp.exists() or destination.stat().st_size > tmp.stat().st_size:
                safe_replace(destination, tmp)
                print(f"[spice-download] moved incomplete file to resume cache: {tmp}", flush=True)
        else:
            safe_unlink(destination)
            print("[spice-download] removed invalid file; re-downloading", flush=True)

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix(destination.suffix + ".part")
    if force and tmp.exists():
        safe_unlink(tmp)
    if force and destination.exists():
        safe_unlink(destination)
    print(f"[spice-download] downloading {url}", flush=True)
    print(f"[spice-download] -> {destination}", flush=True)
    if expected_size:
        print(f"[spice-download] expected size: {expected_size / (1024 * 1024):.1f} MiB", flush=True)

    total = expected_size
    cached_size = tmp.stat().st_size if tmp.exists() else 0
    if total and cached_size >= total:
        print(f"[spice-download] using complete resume cache: {tmp}", flush=True)
    else:
        for attempt in range(1, max(1, retries) + 1):
            try:
                total = download_once(url, tmp, timeout, total)
            except Exception as exc:
                if attempt >= max(1, retries):
                    raise RuntimeError(f"download failed after {attempt} attempt(s): {exc}") from exc
                print(f"[spice-download] attempt {attempt} failed: {exc}", flush=True)
                print(f"[spice-download] retrying in {retry_delay:g}s", flush=True)
                time.sleep(retry_delay)
                continue

            current = tmp.stat().st_size if tmp.exists() else 0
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

    safe_replace(tmp, destination)
    valid, detail = validate_existing_kernel(destination)
    if not valid:
        raise RuntimeError(f"downloaded kernel failed validation: {destination}\n{detail}")
    print(f"[spice-download] wrote {destination} ({destination.stat().st_size / (1024 * 1024):.1f} MiB)")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download local SPICE kernels for CDE2.")
    parser.add_argument("--output-dir", default=str(DEFAULT_DIR), help="Directory for kernel files.")
    parser.add_argument(
        "--kernel",
        action="append",
        choices=sorted(KERNELS),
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
    if args.list:
        for key, meta in KERNELS.items():
            print(f"{key}: {meta['filename']} - {meta['description']}")
            print(f"  {meta['url']}")
        return

    selected = args.kernel or ["de440", "naif0012"]
    output_dir = Path(args.output_dir)
    try:
        for key in selected:
            meta = KERNELS[key]
            download(meta["url"], output_dir / meta["filename"], args.force, args.timeout, args.retries, args.retry_delay)
    except KeyboardInterrupt:
        print("\n[spice-download] interrupted", file=sys.stderr)
        raise SystemExit(130)
    except (HTTPError, URLError, OSError, RuntimeError) as exc:
        print(f"[spice-download] failed: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
