"""Recoverable two-file Rail/config adoption, used only with consumers stopped."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import uuid

from cde2.streams.rail_table import RailTable


def _sync_directory(path):
    if os.name != 'nt':
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic_bytes(path, data):
    temporary = path.with_name('.'+path.name+'.rail-tmp')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with temporary.open('wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


class RailAdoption:
    def __init__(self, config_path: Path, destination: Path):
        self.config_path = config_path
        self.destination = destination
        self.journal = config_path.with_name(config_path.name+'.rail-transaction.json')

    def _record(self):
        record = json.loads(self.journal.read_text())
        if (record['destination'] != str(self.destination) or record['config'] != str(self.config_path) or
                not isinstance(record['id'], str) or len(record['id']) != 32 or
                any(c not in '0123456789abcdef' for c in record['id'])):
            raise ValueError('Rail transaction journal identity mismatch')
        return record

    def _paths(self, record):
        prefix = '.'+self.destination.name+'.'+record['id']
        return (self.destination.with_name(prefix+'.stage'), self.destination.with_name(prefix+'.backup'))

    def prepare(self, source):
        if self.journal.exists():
            raise RuntimeError('Unrecovered Rail transaction')
        if source.is_symlink() or self.destination.is_symlink():
            raise ValueError('Rail adoption rejects symbolic links')
        table = RailTable(source, verify_all=True)
        record = {'id': uuid.uuid4().hex, 'phase': 'pending', 'destination': str(self.destination),
                  'config': str(self.config_path), 'old_rail': self.destination.exists(),
                  'old_config': base64.b64encode(self.config_path.read_bytes()).decode() if self.config_path.exists() else None}
        stage, backup = self._paths(record)
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            table._file.seek(0)
            with stage.open('xb') as out:
                shutil.copyfileobj(table._file, out, 1024*1024)
                out.flush(); os.fsync(out.fileno())
            verified = RailTable(stage, expected=table.descriptor.to_dict(), verify_all=True)
            verified.close()
            if record['old_rail']:
                record['old_mode'] = stat.S_IMODE(self.destination.stat().st_mode)
                with self.destination.open('rb') as old, backup.open('xb') as out:
                    shutil.copyfileobj(old, out, 1024*1024)
                    out.flush(); os.fsync(out.fileno())
                with backup.open('rb') as old:
                    record['backup_sha256'] = hashlib.file_digest(old,'sha256').hexdigest()
            _sync_directory(stage.parent)
            _atomic_bytes(self.journal, json.dumps(record).encode())
            return table.header, record
        except BaseException:
            if not self.journal.exists():
                stage.unlink(missing_ok=True); backup.unlink(missing_ok=True)
            raise
        finally:
            table.close()

    def promote(self):
        record = self._record()
        stage, _ = self._paths(record)
        os.chmod(stage, 0o444)
        os.replace(stage, self.destination)
        _sync_directory(self.destination.parent)

    def finish(self):
        record = self._record()
        record['phase'] = 'committed'
        try:
            _atomic_bytes(self.journal, json.dumps(record).encode())
        except OSError:
            # A directory fsync may fail after replace. Make the rollback intent
            # durable before the caller restores either of the two files.
            record['phase'] = 'pending'
            _atomic_bytes(self.journal, json.dumps(record).encode())
            raise
        try:
            self._cleanup(record)
        except OSError:
            # The commit point has passed. Cleanup is repeatable at next start;
            # it must not make memory revert to a configuration already committed.
            pass

    def _cleanup(self, record):
        for path in self._paths(record):
            path.unlink(missing_ok=True)
        self.journal.unlink(missing_ok=True)
        _sync_directory(self.journal.parent)

    def recover(self):
        if not self.journal.exists():
            return
        record = self._record()
        if record['phase'] == 'pending':
            _, backup = self._paths(record)
            if record['old_rail']:
                # Copy before replace: recovery itself is safely repeatable.
                if not backup.exists():
                    raise RuntimeError('Rail rollback backup missing')
                with backup.open('rb') as source:
                    if hashlib.file_digest(source,'sha256').hexdigest() != record['backup_sha256']:
                        raise RuntimeError('Rail rollback backup checksum mismatch')
                restore = self.destination.with_name('.'+self.destination.name+'.restore')
                with backup.open('rb') as src, restore.open('wb') as out:
                    shutil.copyfileobj(src, out, 1024*1024)
                    out.flush(); os.fsync(out.fileno())
                os.chmod(restore,record['old_mode'])
                os.replace(restore, self.destination)
            else:
                self.destination.unlink(missing_ok=True)
            _sync_directory(self.destination.parent)
            if record['old_config'] is None:
                self.config_path.unlink(missing_ok=True)
                _sync_directory(self.config_path.parent)
            else:
                _atomic_bytes(self.config_path, base64.b64decode(record['old_config'], validate=True))
            # A crash while removing the backup must not leave a pending
            # journal referring to an already-deleted recovery credential.
            record['phase'] = 'rolled-back'
            _atomic_bytes(self.journal, json.dumps(record).encode())
        elif record['phase'] not in ('committed', 'rolled-back'):
            raise ValueError('Unknown Rail transaction phase')
        self._cleanup(record)
