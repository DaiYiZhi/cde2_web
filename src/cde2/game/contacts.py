"""Frame-level bridge to Jolt's authoritative swept-sphere queries."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import select
import struct
import subprocess

import numpy as np

from cde2.runtime.paths import runtime_paths


_MAGIC = b"CDE2ENC1"
_COUNT = struct.Struct("<I")
_PAIR = struct.Struct("<8d")
_HIT = struct.Struct("<IIdI")
_TOTAL = struct.Struct("<Q")
_MARKER = 0xffffffff
_MAX_BODIES = 65536


@dataclass(frozen=True)
class Contact:
    time_s: float
    bodies: tuple[str, str]


class JoltContacts:
    def __init__(self, executable: Path | None = None):
        program = executable or os.environ.get("CDE2_JOLT_EXECUTABLE") or runtime_paths().app_root / "bin/JoltConsumer"
        self.process = subprocess.Popen([str(program), "--encounter-frames"], bufsize=0,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.last_candidate_count = 0
        try:
            os.set_blocking(self.process.stdin.fileno(), False)
            if self._read_exact(len(_MAGIC)) != _MAGIC:
                raise RuntimeError("Unexpected Jolt encounter protocol")
        except BaseException:
            self.close()
            raise

    def _read(self, size):
        if not select.select([self.process.stdout], [], [], 5)[0]:
            raise RuntimeError("Jolt encounter query timed out")
        data = os.read(self.process.stdout.fileno(), size)
        if not data:
            raise RuntimeError("Jolt encounter process exited before completing a frame")
        return data

    def _read_exact(self, size):
        data = bytearray()
        while len(data) < size:
            data.extend(self._read(size - len(data)))
        return data

    def _write(self, data):
        fd = self.process.stdin.fileno()
        remaining = memoryview(data).cast("B")
        while remaining:
            if not select.select([], [fd], [], 5)[1]:
                raise RuntimeError("Jolt encounter input timed out")
            sent = os.write(fd, remaining)
            remaining = remaining[sent:]

    def _hits(self, request, payload):
        """Drain one reply completely before allowing another frame onto the pipe."""
        body_count = 2 if request == _MARKER else request
        try:
            self._write(_COUNT.pack(request))
            self._write(payload)
            tail = b""
            while True:
                data = tail + self._read(64 * 1024)
                offset = 0
                while len(data) - offset >= _HIT.size:
                    a, b, fraction, touching = _HIT.unpack_from(data, offset)
                    offset += _HIT.size
                    if a == _MARKER:
                        if b == 0:  # Progress during a long search without hits.
                            continue
                        if b != _MARKER:
                            raise RuntimeError("Invalid Jolt encounter control record")
                        footer = data[offset:]
                        if len(footer) > _TOTAL.size:
                            raise RuntimeError("Trailing bytes in Jolt encounter reply")
                        footer += self._read_exact(_TOTAL.size - len(footer))
                        self.last_candidate_count, = _TOTAL.unpack(footer)
                        return
                    if not (a < b < body_count and 0.0 <= fraction <= 1.0 and touching in (0, 1)):
                        raise RuntimeError("Invalid Jolt encounter contact")
                    yield a, b, fraction, bool(touching)
                tail = data[offset:]
        except BaseException:
            # A partially written request or partially consumed reply cannot be retried.
            self.close()
            raise

    def cast(self, radius_a, radius_b, start, end):
        """Query an individual relative trajectory directly (no world-space broad phase)."""
        values = (radius_a, radius_b, *start, *end)
        if not all(map(math.isfinite, values)):
            raise ValueError("Non-finite encounter geometry")
        result = (-1.0, False)
        for _, _, fraction, touching in self._hits(_MARKER, _PAIR.pack(*values)):
            result = (fraction, touching)
        return result

    def between_frame(self, ids, rows, start_s, step_s):
        """Send one contiguous little-endian FP64 (radius, start.xyz, end.xyz) frame."""
        if len(ids) > _MAX_BODIES:
            raise ValueError("Encounter frame exceeds the Jolt body limit")
        if rows.shape != (len(ids), 7) or rows.dtype != np.dtype("<f8") or not rows.flags.c_contiguous:
            raise ValueError("Invalid encounter frame buffer")
        if len(ids) < 2:
            self.last_candidate_count = 0
            return []
        contacts = [Contact(start_s + fraction * step_s, (ids[a], ids[b]))
                    for a, b, fraction, _ in self._hits(len(ids), rows)]
        contacts.sort(key=lambda event: (event.time_s, event.bodies))
        return contacts

    def between(self, radii, before, after, start_s, step_s):
        """Mapping-based entry point for callers without a packed encounter frame."""
        ids = tuple(radii)
        if len(ids) < 2:
            self.last_candidate_count = 0
            return []
        rows = np.empty((len(ids), 7), dtype="<f8")
        for i, key in enumerate(ids):
            rows[i] = (radii[key], *before[key], *after[key])
        if not np.isfinite(rows).all() or np.any(rows[:, 0] < 0):
            raise ValueError("Invalid encounter geometry")
        return self.between_frame(ids, rows, start_s, step_s)

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        finally:
            self.process.stdout.close()
