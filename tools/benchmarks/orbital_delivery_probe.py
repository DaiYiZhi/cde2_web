"""Request-level Dashboard attribution, installed only in diagnostic processes.

No element/read logging. The recursive sanitizer runs its original bytecode with
an isolated global binding, so only its outer call is timed. All records stay in
memory until the service is closed. Queue/send intervals are separate from the
exclusive synchronous broadcast phases and must not be added to them.
"""
from __future__ import annotations

import json
import time
import types


def install(module):
    clock = time.perf_counter
    records, current, messages = [], [], {}
    original_safe = module._json_safe
    namespace = dict(original_safe.__globals__)
    recursive = types.FunctionType(original_safe.__code__, namespace)
    namespace['_json_safe'] = recursive

    def timed(name, function, *args, **kwargs):
        start = clock()
        try:
            return function(*args, **kwargs)
        finally:
            if current:
                row = current[-1]
                row[name] = row.get(name, 0.) + (clock()-start)*1000

    module._json_safe = lambda value: timed('safe_ms', recursive, value)
    module.json = types.SimpleNamespace(loads=json.loads,
        dumps=lambda *a, **kw: timed('encode_ms', json.dumps, *a, **kw))

    def create(cls, payload, kind=''):
        # Same operations as _Message.create; split only the UTF-8 allocation.
        start = clock()
        size = len(payload.encode('utf-8')) if isinstance(payload, str) else len(payload)
        elapsed = (clock()-start)*1000
        message = cls(payload, kind if kind in module._TELEMETRY else None, size)
        if current:
            row = current[-1]
            row['utf8_ms'] = elapsed
            row['bytes'] = size
            messages[id(payload)] = row
        return message
    module._Message.create = classmethod(create)

    class Lock:
        def __init__(self, lock):
            self.lock = lock
        def __enter__(self):
            start = clock()
            self.lock.acquire()
            self.entered = clock()
            if current:
                current[-1]['lock_wait_ms'] = (self.entered-start)*1000
            return self
        def __exit__(self, *args):
            if current:
                current[-1]['lock_hold_ms'] = (clock()-self.entered)*1000
            self.lock.release()

    original = module.DashboardServer

    class Measured(original):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._lock = Lock(self._lock)
        def broadcast(self, data):
            trajectory = data.get('trajectory', {}) if isinstance(data, dict) else {}
            row = {'request_id': data.get('request_id') if isinstance(data, dict) else None,
                   'revision': data.get('edit_revision') if isinstance(data, dict) else None,
                   'kind': trajectory.get('kind'), 'sequence': trajectory.get('sequence'),
                   'broadcast_start': clock()}
            current.append(row)
            try:
                return super().broadcast(data)
            finally:
                row['broadcast_end'] = clock()
                row['broadcast_ms'] = (row['broadcast_end']-row['broadcast_start'])*1000
                row['lock_state_ms'] = row.get('lock_hold_ms', 0.)-row.get('enqueue_ms', 0.)
                row['other_ms'] = row['broadcast_ms']-sum(row.get(k, 0.) for k in
                    ('safe_ms', 'encode_ms', 'utf8_ms', 'lock_wait_ms', 'lock_hold_ms'))
                current.pop()
                records.append(row)
        def _enqueue(self, client, message):
            start = clock()
            super()._enqueue(client, message)
            if current:
                row = current[-1]
                row['enqueue_ms'] = row.get('enqueue_ms', 0.)+(clock()-start)*1000
                row['enqueued_at'] = clock()
        async def _send_client(self, ws, client):
            send = ws.send_str
            async def measured(payload, **kwargs):
                row = messages.pop(id(payload), None)
                start = clock()
                try:
                    await send(payload, **kwargs)
                finally:
                    if row is not None:
                        row.setdefault('sends', []).append({'start': start, 'end': clock(),
                            'queue_ms': (start-row.get('enqueued_at', start))*1000})
            ws.send_str = measured
            return await super()._send_client(ws, client)

    module.DashboardServer = Measured
    return records
