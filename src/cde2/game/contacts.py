"""Swept contacts between successive authoritative orbital states."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
import math
import os
from pathlib import Path
import select
import subprocess

from cde2.runtime.paths import runtime_paths


@dataclass(frozen=True)
class Contact:
    time_s: float
    bodies: tuple[str, str]


class JoltContacts:
    def __init__(self, executable: Path | None = None):
        program = executable or os.environ.get("CDE2_JOLT_EXECUTABLE") or runtime_paths().app_root / "bin/JoltConsumer"
        self.process = subprocess.Popen([str(program), "--encounter-casts"], text=True, bufsize=1,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            if self._reply() != "CDE2-JOLT-CAST-1":
                raise RuntimeError("Unexpected Jolt encounter protocol")
        except BaseException:
            self.close()
            raise

    def _reply(self):
        if not select.select([self.process.stdout], [], [], 5)[0]:
            raise RuntimeError("Jolt encounter query timed out")
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Jolt encounter process exited")
        return line.strip()

    def cast(self, radius_a, radius_b, start, end):
        # A swept bounding box only culls distant pairs. Every reported hit
        # comes from Jolt's narrow phase in the second sphere's local frame.
        extent = radius_a + radius_b
        if any(min(a, b) > extent or max(a, b) < -extent for a, b in zip(start, end)):
            return -1.0, False
        values = (radius_a, radius_b, *start, *end)
        if not all(math.isfinite(x) for x in values):
            raise ValueError("Non-finite encounter geometry")
        self.process.stdin.write(" ".join(map(str, values)) + "\n")
        self.process.stdin.flush()
        fraction, touching = self._reply().split()
        return float(fraction), touching == "1"

    def between(self, radii, before, after, start_s, step_s):
        """Return chronological spacecraft contact events without altering the scene."""
        contacts = []
        for a, b in combinations(radii, 2):
            start = tuple(x-y for x, y in zip(before[a], before[b]))
            end = tuple(x-y for x, y in zip(after[a], after[b]))
            fraction, _ = self.cast(radii[a], radii[b], start, end)
            if fraction >= 0:
                contacts.append(Contact(start_s + fraction * step_s, (a, b)))
        return sorted(contacts, key=lambda event: (event.time_s, event.bodies))

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        finally:
            self.process.stdout.close()
