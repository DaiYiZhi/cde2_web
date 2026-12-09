"""Versioned, read-only Rail files. Physics policy belongs to the file.

The descriptor is sealed once from the same descriptor that supplies the data.
Each reader owns its bounded frame cache; no caller receives cache aliases.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import struct
from threading import Lock

import numpy as np

MAGIC = b"CDE2TRK1"
MAGIC_V2 = b"CDE2TRK2"
HEADER_MAX = 4 * 1024 * 1024
_ROW = struct.Struct('<6d')

# Generation defaults, never an override for an existing file's physics policy.
# P4 budgets cover the 28-body, 365-day fixture; other inputs need validation.
DEFAULT_RAIL_INTERPOLATION = "hermite-v1"
DEFAULT_RAIL_SAMPLE_SECONDS = 120.0


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate Rail metadata key: '+key)
        result[key] = value
    return result


@dataclass(frozen=True)
class RailDescriptor:
    encoded: bytes

    def to_dict(self):
        return json.loads(self.encoded)


def hermite(a, b, u, h):
    if u == 0:
        return tuple(a)
    if u == 1:
        return tuple(b)
    position, velocity = [], []
    for j in range(3):
        d = b[j] - a[j]
        c1 = h*a[j+3]
        c2 = 3*d - 2*c1 - h*b[j+3]
        c3 = -2*d + c1 + h*b[j+3]
        position.append(a[j] + u*(c1 + u*(c2 + u*c3)))
        velocity.append((c1 + u*(2*c2 + 3*u*c3))/h)
    return tuple(position + velocity)


class RailTable:
    def __init__(self, path: Path, *, expected=None, verify_all=False):
        self.path = Path(path)
        self._file = self.path.open('rb')
        self._frame_cache = OrderedDict()
        self._read_lock = Lock()
        try:
            before = os.fstat(self._file.fileno())
            self.magic = self._file.read(8)
            if self.magic not in (MAGIC, MAGIC_V2):
                raise ValueError('Unsupported Rail cache magic')
            encoded_length = self._file.read(4)
            if len(encoded_length) != 4:
                raise ValueError('Truncated Rail header length')
            length, = struct.unpack('<I', encoded_length)
            if not 0 < length <= HEADER_MAX:
                raise ValueError('Invalid Rail header length')
            raw = self._file.read(length)
            self.header = json.loads(raw.decode('utf-8'), object_pairs_hook=_object)
            if len(raw) != length or not isinstance(self.header, dict):
                raise ValueError('Invalid Rail header')
            self.data_offset = 12+length
            for key in ('frame_count', 'body_count'):
                value = self.header.get(key)
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    raise ValueError(f'Invalid Rail {key}')
            self.frame_count = self.header['frame_count']
            self.body_count = self.header['body_count']
            self.sample_dt = float(self.header['sample_dt_seconds'])
            if not math.isfinite(self.sample_dt):
                raise ValueError('Non-finite Rail sample interval')
            self.bodies = self.header['bodies']
            if not isinstance(self.bodies, list) or len(self.bodies) != self.body_count:
                raise ValueError('Rail body metadata count mismatch')
            expected_size = self.data_offset+self.frame_count*self.body_count*48
            if before.st_size != expected_size:
                raise ValueError('Rail data size mismatch')
            self.hermite = self.magic == MAGIC_V2
            policy = self.header.get('interpolation')
            if self.hermite:
                if (self.header.get('schema') != 'cde2.trajectory_rails.v2' or
                        self.header.get('version') != 2 or policy != 'hermite-v1'):
                    raise ValueError('Unsupported Rail v2 policy')
            elif policy not in (None, 'linear_or_hermite_runtime', 'linear-v1'):
                raise ValueError('Unsupported legacy Rail policy')
            self.interpolation = 'hermite-v1' if self.hermite else 'linear-v1'
            self.start = float(self.header.get('t_start_seconds', 0)) if self.hermite else 0.0
            self.end = float(self.header.get('t_end_seconds', self.header.get('duration_seconds',
                             (self.frame_count-1)*self.sample_dt)))
            if self.hermite:
                self._validate_v2()
            digest = hashlib.sha256(self.magic+encoded_length+raw)
            while chunk := self._file.read(1024*1024):
                digest.update(chunk)
                if (self.hermite or verify_all) and not np.isfinite(np.frombuffer(chunk, dtype='<f8')).all():
                    raise ValueError('Non-finite Rail state')
            after = os.fstat(self._file.fileno())
            if self._stat_key(before) != self._stat_key(after):
                raise ValueError('Rail changed during validation')
            self.file_stat = self._stat_key(after)
            self.descriptor = RailDescriptor(json.dumps({
                'sha256': digest.hexdigest(), 'format': self.magic.decode(), 'interpolation': self.interpolation,
                'start_s': self.start, 'end_s': self.end, 'sample_dt_s': self.sample_dt,
                'frame_count': self.frame_count, 'body_count': self.body_count,
                'units': self.header.get('units'), 'frame': self.header.get('frame'),
                'observer': self.header.get('observer'), 'abcorr': self.header.get('abcorr'),
                'time_basis': self.header.get('time_basis'), 'epoch': self.header.get('epoch'),
                'et_start_seconds_tdb': self.header.get('et_start_seconds_tdb'),
            }, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())
            if expected is not None and self.descriptor.to_dict() != expected:
                raise ValueError('Rail content or interpolation identity mismatch')
        except (KeyError, TypeError, OverflowError, RecursionError) as exc:
            self.close()
            raise ValueError('Invalid Rail metadata') from exc
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _stat_key(stat):
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    def _validate_v2(self):
        h = self.header
        for key in ('version','sample_dt_seconds','t_start_seconds','t_end_seconds',
                    'duration_seconds','et_start_seconds_tdb'):
            value=h.get(key)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
                raise ValueError('Invalid numeric Rail metadata: '+key)
        if (self.frame_count < 2 or self.sample_dt <= 0 or not math.isfinite(self.start) or
                not math.isfinite(self.end) or self.end <= self.start or
                self.sample_dt < math.ulp(max(abs(self.start),abs(self.end))) or
                not 0 < self.end-(self.start+(self.frame_count-2)*self.sample_dt) <= self.sample_dt or
                self.start+self.sample_dt == self.start or h.get('duration_seconds') != self.end-self.start):
            raise ValueError('Invalid Hermite Rail coverage or final interval')
        units = h.get('units', {})
        if (not isinstance(units, dict) or units.get('position') not in ('cm', 'm', 'km') or
                units.get('velocity') != units.get('position', '')+'/s' or
                units.get('mass') != 'kg' or units.get('time') != 's'):
            raise ValueError('Invalid Hermite Rail units')
        if not all(isinstance(h.get(key), str) and h[key] for key in ('frame', 'observer', 'abcorr', 'epoch')):
            raise ValueError('Missing Hermite Rail time/frame metadata')
        if not math.isfinite(float(h.get('et_start_seconds_tdb', math.nan))) or not isinstance(h.get('source'), dict):
            raise ValueError('Missing Hermite Rail provenance')
        if any(not isinstance(b, dict) for b in self.bodies):
            raise ValueError('Invalid Rail body metadata')
        for body in self.bodies:
            for key in ('radius','mass_kg'):
                value=body.get(key,0)
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
                    raise ValueError('Invalid Rail physical body metadata: '+key)
        ids = [b.get('body_id') for b in self.bodies]
        if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError('Invalid Rail body IDs')

    def require_coverage(self, start, end):
        if self.hermite and (not math.isfinite(start) or not math.isfinite(end) or
                             start > end or start < self.start or end > self.end):
            raise ValueError(f'Rail coverage [{self.start}, {self.end}] does not include [{start}, {end}]')

    def close(self):
        with self._read_lock:
            self._frame_cache.clear()
            self._file.close()

    def _block(self, frame, first, count):
        # Immutable bytes can be shared by simultaneous predictions. Only the
        # descriptor cursor and the bounded read cache need synchronization.
        key = (frame, first, count)
        with self._read_lock:
            raw = self._frame_cache.get(key)
            if raw is None:
                self._file.seek(self.data_offset + (frame*self.body_count + first)*_ROW.size)
                raw = self._file.read(count*_ROW.size)
                if len(raw) != count*_ROW.size:
                    raise ValueError('Truncated Rail state')
                self._frame_cache[key] = raw
                if len(self._frame_cache) > 8:
                    self._frame_cache.popitem(last=False)
            return raw

    def _interval(self, t_seconds):
        t = float(t_seconds)
        if not math.isfinite(t):
            raise ValueError('Non-finite Rail query time')
        self.require_coverage(t, t)
        if self.hermite:
            left = min(int((t-self.start)/self.sample_dt), self.frame_count-2)
            def knot(index):
                return self.end if index==self.frame_count-1 else self.start+index*self.sample_dt
            if left and t<knot(left): left-=1
            if left<self.frame_count-2 and t>=knot(left+1): left+=1
            t0 = knot(left)
            h = knot(left+1)-t0
            u = (t-t0)/h
        else:
            position = 0 if self.frame_count <= 1 or self.sample_dt <= 0 else max(0., min(t/self.sample_dt, self.frame_count-1))
            left = int(position)
            u, h = position-left, self.sample_dt
        right = left+1 if left+1 < self.frame_count and (self.hermite or self.sample_dt>0) else left
        return left, right, u, h

    def sample_selected(self, t_seconds, indices):
        left, right, u, h = self._interval(t_seconds)
        indices = tuple(indices)
        if any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < self.body_count for i in indices):
            raise ValueError('Invalid Rail body index')
        if not indices:
            return []
        if len(indices) > 4 and self.body_count <= 64*len(indices):
            rows = self._interpolate(left, right, u, h, list(indices))
            return list(map(tuple, rows.tolist()))

        def read(frame):
            if self.body_count <= 64:
                block = self._block(frame, 0, self.body_count)
                return [_ROW.unpack_from(block, i*_ROW.size) for i in indices]
            rows = []
            for i in indices:
                first = (i // 64) * 64
                block = self._block(frame, first, min(64, self.body_count-first))
                rows.append(_ROW.unpack_from(block, (i-first)*_ROW.size))
            return rows

        if self.hermite and u == 1:
            result = read(right)
        else:
            result = read(left)
            if self.hermite and u != 0:
                result = [hermite(a, b, u, h) for a, b in zip(result, read(right))]
            elif not self.hermite and left != right:
                result = [tuple(x+(y-x)*u for x, y in zip(a, b)) for a, b in zip(result, read(right))]
        if not all(all(map(math.isfinite, row)) for row in result):
            raise ValueError('Non-finite Rail state')
        return result

    def _interpolate(self, left, right, u, h, selection):
        def read(frame):
            data = self._block(frame, 0, self.body_count)
            rows = np.frombuffer(data, dtype='<f8').reshape(-1, 6)
            return rows if selection is None else rows[selection]

        if left == right or (self.hermite and u in (0, 1)):
            result = read(right if u == 1 else left).copy()
        else:
            a, b = read(left), read(right)
            if self.hermite:
                d = b[:, :3] - a[:, :3]
                c1 = h*a[:, 3:]
                end = h*b[:, 3:]
                c2 = 3*d - 2*c1 - end
                c3 = -2*d + c1 + end
                result = np.empty_like(a)
                result[:, :3] = a[:, :3] + u*(c1 + u*(c2 + u*c3))
                result[:, 3:] = (c1 + u*(2*c2 + 3*u*c3))/h
            else:
                result = a + (b-a)*u
        if not np.isfinite(result).all():
            raise ValueError('Non-finite Rail state')
        return result

    def sample_array(self, t_seconds):
        """Return an owned (body, position/velocity) array in file order."""
        return self._interpolate(*self._interval(t_seconds), None)

    def sample(self, t_seconds):
        if self.body_count <= 4:
            return self.sample_selected(t_seconds, range(self.body_count))
        return list(map(tuple, self.sample_array(t_seconds).tolist()))
