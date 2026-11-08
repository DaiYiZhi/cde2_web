"""Bounded capacity diagnostics against an explicitly verified installation.

Instrumentation is process-local; installed files and production defaults stay
unchanged. Diagnostic durations are not performance adoption measurements.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types

import orbital_h2 as h2
import orbital_h2_browser as browser_base
import orbital_p1 as p1
import orbital_running_sentinel as sentinel


def instrument(config):
    h2.setup(config)
    from cde2.maneuvers import service
    from cde2.runtime import delivery

    log = open(Path(config['scratch'])/'capacity.jsonl', 'x', buffering=65536)
    lock, local = threading.Lock(), threading.local()

    def record(kind, began, **fields):
        ended = time.monotonic()
        with lock:
            log.write(json.dumps({'kind': kind, 'begin': began, 'end': ended,
                'elapsed_ms': (ended-began)*1000, **fields})+'\n')

    def identity(packet):
        return {k: packet.get(k) for k in ('type', 'request_id', 'snapshot_id', 'edit_revision', 'trajectory')}

    # Rebind the original recursive function to its own globals so recording
    # adds one boundary call, not a wrapper call for every Float64 scalar.
    original = delivery.freeze
    scope = dict(original.__globals__)
    detached = types.FunctionType(original.__code__, scope, original.__name__, original.__defaults__)
    scope['freeze'] = detached

    def freeze(packet, budget=delivery.MAX_BYTES):
        began = time.monotonic()
        owned, charge = detached(packet, budget)
        record('detach_charge', began, charge=charge, **identity(packet) if isinstance(packet, dict) else {})
        return owned, charge
    delivery.freeze = freeze

    original_lists = service.trajectory_lists
    def materialize(value, **kwargs):
        began = time.monotonic()
        result = original_lists(value, **kwargs)
        record('materialize', began, request_id=getattr(local, 'request_id', None),
            points=len(result.get('times_s', [])), bodies=len(result.get('tracks_m', {})))
        return result
    service.trajectory_lists = materialize
    original_deliver = service.ManeuverService._deliver
    def deliver(self, packet, completed, job, command, **kwargs):
        chunks = original_deliver(self, packet, completed, job, command, **kwargs)
        while True:
            local.request_id = command['request_id']
            try:
                value = next(chunks)
            except StopIteration:
                return
            finally:
                local.request_id = None
            yield value
    service.ManeuverService._deliver = deliver

    def dumps(packet, **kwargs):
        began = time.monotonic()
        result = json.dumps(packet, **kwargs)
        local.frame = {**identity(packet), 'encode_end': time.monotonic(),
                       'remaining': len(result.encode())+1, 'encoded_bytes': len(result.encode())+1}
        record('encode', began, **local.frame)
        return result
    delivery.json = types.SimpleNamespace(dumps=dumps, loads=json.loads)
    original_connect = delivery.socket.create_connection

    class ObservedSocket:
        def __init__(self, sock):
            self.sock = sock
        def __getattr__(self, name):
            return getattr(self.sock, name)
        def send(self, value):
            count = self.sock.send(value)
            frame = getattr(local, 'frame', None)
            if frame:
                frame['remaining'] -= count
                if frame['remaining'] == 0:
                    record('send_complete', frame['encode_end'], **frame)
                    local.frame = None
            return count

    delivery.socket = types.SimpleNamespace(create_connection=lambda *a, **k: ObservedSocket(original_connect(*a, **k)),
        socketpair=delivery.socket.socketpair, SHUT_RDWR=delivery.socket.SHUT_RDWR)
    original_enqueue = delivery.TCPSink._enqueue
    def enqueue(self, packet, options=None):
        began = time.monotonic()
        value = original_enqueue(self, packet, options)
        with self.lock:
            fields = dict(pending_bytes=self.pending_bytes, inflight_bytes=self.inflight_bytes,
                queued_messages=len(self.queue), peak_bytes=self.peak_bytes, epoch=self.epoch,
                failures=self.failures, max_bytes=self.max_bytes)
        record('enqueue', began, **fields, **identity(packet) if isinstance(packet, dict) else {})
        return value
    delivery.TCPSink._enqueue = enqueue
    return log


def observe_capacity(config):
    h2.setup(config)
    from cde2.maneuvers.service import ManeuverService
    log = open(Path(config['scratch'])/'capacity-state.jsonl', 'x', buffering=65536)
    original = ManeuverService.poll
    def poll(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        sink = args[0] if args else None
        active = self.pending[1] if self.pending else self.delivery[1] if self.delivery else {}
        worker = self.worker
        upstream = None
        if worker is not None:
            mailbox = worker.mailbox
            upstream = {'pending_bytes': mailbox.pending_bytes, 'messages': len(mailbox.messages),
                'error': mailbox.error, 'generation': worker.generation,
                'retained_parts': len(mailbox.assembler.parts) if mailbox.assembler else 0}
        # Baseline poll has no sink parameter; its sink_write evidence still
        # reports failures. Candidate reserves/accepts synchronously inside poll.
        downstream = None
        if sink is not None:
            with sink.lock:
                downstream = {key: getattr(sink, key, 0) for key in
                    ('pending_bytes', 'inflight_bytes', 'reserved_bytes', 'peak_bytes', 'failures', 'epoch')}
                downstream['queued_messages'] = len(sink.queue)
        log.write(json.dumps({'at': time.monotonic(), 'request_id': active.get('request_id'),
            'upstream': upstream, 'downstream': downstream, 'result_cache_bytes': self.result_bytes,
            'has_delivery': self.delivery is not None, 'has_deferred_packet': getattr(self, 'delivery_next', None) is not None})+'\n')
        return result
    ManeuverService.poll = poll
    return log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installation', type=Path, required=True)
    parser.add_argument('--rail', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--running', action='store_true', help='Use the registered running sentinel, without detailed instrumentation')
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(sentinel.ROOT):
        parser.error('Evidence must be outside source')
    output.mkdir(parents=True, exist_ok=False)
    identity = browser_base.verify(args.installation)[0]
    config = dict(installation=identity['path'], rail=str(args.rail.resolve()),
        rail_sha256=p1.digest(args.rail), scratch=str(output), python=sys.executable,
        preflight=args.preflight if args.running else True,
        duration_s=(80 if args.preflight else 300) if args.running else 45,
        running=args.running, helper=str(Path(__file__)))
    sentinel.write_json(output/'registration.json', {**config, 'schema': 'cde2.capacity-experiment.v1',
        'installation_identity': identity, 'requests': [256, 8192], 'request_observation_s': 30,
        'instrumented': not args.running, 'stop': 'Retain every completed run; apply execution-registration.json gates before expansion.',
        'budgets': {'authority_ms': 50, 'authority_gap_ms': 100, 'jolt_ms': 1000/60,
            'telemetry_ms': 100, 'telemetry_gap_ms': 100, 'latest_ms': 250, 'settle_ms': 1000, 'large_ms': 5000},
        'scope': '1x, one ship, 28 adopted Hermite Rail bodies, future trails off; independent Jolt Rail chain',
        'scripts': {p.name: p1.digest(p) for p in (Path(__file__), Path(__file__).with_suffix('.mjs'),
            Path(sentinel.__file__), Path(sentinel.__file__).with_suffix('.mjs'),
            Path(__file__).with_name('orbital_browser_observer.mjs'))}})
    script = Path(sentinel.__file__).with_suffix('.mjs') if args.running else Path(__file__).with_suffix('.mjs')
    run = subprocess.run(['node', str(script)], input=json.dumps(config),
                         text=True, capture_output=True, timeout=config['duration_s']+180)
    (output/'stdout.log').write_text(run.stdout)
    (output/'stderr.log').write_text(run.stderr)
    sentinel.write_json(output/'exit.json', {'exit': run.returncode})
    print(json.dumps({'output': str(output), 'exit': run.returncode}), flush=True)
    if run.returncode:
        raise RuntimeError(run.stderr[-6000:])


if __name__ == '__main__':
    if '--stream' in sys.argv:
        config = json.loads(sys.stdin.readline())
        log = observe_capacity(config) if config.get('running') else instrument(config)
        try:
            sentinel.stream(config)
        finally:
            log.close()
    elif '--serve' in sys.argv:
        sentinel.__file__ = __file__  # Reuse the fixture, selecting this instrumented child only.
        asyncio.run(sentinel.serve(json.loads(sys.stdin.readline())))
    else:
        main()
