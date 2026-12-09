"""Recover children of a failed Linux Operator using their launch identity."""
from __future__ import annotations

import json
import ctypes
import os
from pathlib import Path
import signal
import sys
import time


def _stat(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
        return int(fields[19]), int(fields[2]), fields[0] == b"Z"
    except (FileNotFoundError, ProcessLookupError):
        return None


def _pidfd_call(function, *args):
    # Some Conda Pythons omit os.pidfd_open when built with older headers.
    result = function(*args)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


class ChildRuns:
    def __init__(self, state_dir):
        self.directory = Path(state_dir).resolve() / "child-runs"
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.libc = ctypes.CDLL(None, use_errno=True)

    @classmethod
    def for_state(cls, directory):
        return cls(directory) if sys.platform == "linux" and directory is not None else None

    def prepare(self, run, slot):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        record = {"run": run, "slot": slot, "directory": str(self.directory), "boot": self.boot,
                  "owner": os.getpid(), "owner_ticks": _stat(os.getpid())[0]}
        self._write(record)
        return record

    def _write(self, record):
        path = self.directory / (record["run"] + ".json")
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(record, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)

    def started(self, record, pid):
        identity = _stat(pid)
        if identity:
            record.update(pid=pid, start_ticks=identity[0], pgid=identity[1])
            self._write(record)

    def environment(self, run):
        return {**os.environ, "CDE2_CHILD_LAUNCH": str(self.directory / run)}

    def recover(self):
        for path in self.directory.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("directory") != str(self.directory) or record.get("run") != path.stem:
                raise ValueError(f"Child launch identity mismatch: {path}")
            if record["boot"] != self.boot:
                path.unlink(missing_ok=True)
                continue
            owner = _stat(record["owner"])
            if not owner or owner[2] or owner[0] != record["owner_ticks"]:
                self.finish(record)

    def finish(self, record):
        marker = os.fsencode("CDE2_CHILD_LAUNCH=" + str(self.directory / record["run"]))
        started = time.monotonic()
        while True:
            found = False
            for proc in Path("/proc").iterdir():
                if not proc.name.isdecimal():
                    continue
                pid = int(proc.name)
                if record.get("pgid") is not None:
                    ident = _stat(pid)
                    if not ident or ident[1] != record["pgid"] or ident[2]:
                        continue
                try:
                    fd = _pidfd_call(self.libc.pidfd_open, pid, 0)
                except ProcessLookupError:
                    continue
                try:
                    ident = _stat(pid)
                    if not ident or ident[2] or record.get("pgid", ident[1]) != ident[1]:
                        continue
                    if pid == record.get("pid") and ident[0] != record["start_ticks"]:
                        continue
                    if marker not in (proc / "environ").read_bytes().split(b"\0"):
                        continue
                    elapsed = time.monotonic() - started
                    if elapsed > 5:
                        raise RuntimeError(f"Owned child {pid} did not exit")
                    _pidfd_call(self.libc.pidfd_send_signal, fd, signal.SIGTERM if elapsed < 2 else signal.SIGKILL, None, 0)
                    found = True
                except PermissionError:
                    if pid == record.get("pid") and ident and ident[0] == record["start_ticks"]:
                        raise
                except (FileNotFoundError, ProcessLookupError):
                    continue
                finally:
                    os.close(fd)
            if not found:
                (self.directory / (record["run"] + ".json")).unlink(missing_ok=True)
                return
            time.sleep(.05)
