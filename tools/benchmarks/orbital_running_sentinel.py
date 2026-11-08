"""One bounded, real-running Rail/browser/Jolt diagnostic via managed WSL.

Uses verified installations, an explicit Rail and disposable state. This is not
an optimization or an adoption gate. No public Operator connection is made.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
from pathlib import Path
import platform
import signal
import socket
import subprocess
import sys
import threading
import time
import weakref

import orbital_h2 as h2
import orbital_h2_browser as browser_base
import orbital_p1 as p1
from orbital_rail_lifecycle import resources

ROOT = Path(__file__).resolve().parents[2]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False))


def observed_worker(worker, pids):
    """A closed multiprocessing.Process deliberately rejects its pid property."""
    if worker is None:
        return None
    try:
        pid = worker.process.pid
    except ValueError:
        pid = pids.get(worker)
    else:
        pids[worker] = pid
    return {'pid': pid, 'generation': worker.generation, 'closed': worker.closed}


def stream(config):
    """Instrument method boundaries without editing the installed runtime."""
    h2.setup(config)
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.service import ManeuverService
    from cde2.runtime.delivery import TCPSink
    from cde2.streams import rails
    log = open(Path(config['scratch'])/'authority.jsonl', 'x', buffering=65536)
    log_lock = threading.Lock()

    def record(kind, **data):
        with log_lock:
            log.write(json.dumps({'kind': kind, 'at': time.monotonic(), **data})+'\n')

    for name in ('advance', 'advance_to_boundary'):
        original = getattr(FlightDynamics, name)
        def measured(self, target, *args, _fn=original, _name=name, **kwargs):
            before, began = float(self.sim.t), time.monotonic()
            value = _fn(self, target, *args, **kwargs)
            ended = time.monotonic()
            record('advance', method=_name, begin=began, end=ended,
                   elapsed_ms=(ended-began)*1000, before=before,
                   after=float(self.sim.t), target=target)
            return value
        setattr(FlightDynamics, name, measured)

    worker_pids = weakref.WeakKeyDictionary()
    def worker(service):
        return observed_worker(service.worker, worker_pids)

    for name in ('handle', 'poll'):
        original = getattr(ManeuverService, name)
        def measured(self, *args, _fn=original, _name=name, **kwargs):
            began = time.monotonic()
            active = self.pending[1].get('request_id') if self.pending else None
            value = _fn(self, *args, **kwargs)
            ended = time.monotonic()
            record('service_'+_name, begin=began, end=ended, elapsed_ms=(ended-began)*1000,
                   request=args[0] if _name == 'handle' else None,
                   active_request=active, worker=worker(self))
            return value
        setattr(ManeuverService, name, measured)

    original_write = TCPSink.write
    def measured_write(self, packet):
        began = time.monotonic()
        value = original_write(self, packet)
        ended = time.monotonic()
        record('sink_write', begin=began, end=ended, elapsed_ms=(ended-began)*1000,
               type=packet.get('type'), sim_time=packet.get('time'), request_id=packet.get('request_id'))
        return value
    TCPSink.write = measured_write
    original_failure = TCPSink._failure
    def failure(self, reason):
        with self.lock:
            state = {'already_broken': self.broken, 'pending_bytes': self.pending_bytes,
                     'inflight_bytes': self.inflight_bytes, 'peak_bytes': self.peak_bytes,
                     'max_bytes': self.max_bytes, 'queued_messages': len(self.queue),
                     'request_ids': sorted({p[0]['request_id'] for p in self.queue
                                           if isinstance(p[0], dict) and p[0].get('request_id')})}
        record('tcp_failure', reason=str(reason), **state)
        return original_failure(self, reason)
    TCPSink._failure = failure
    original_close = ManeuverService.close
    def close(self, **kwargs):
        return original_close(self, wait=True)
    ManeuverService.close = close
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        rails.run(rails.parse_args([
            '--input', config['rail'], '--mode', 'tcp', '--host', '127.0.0.1', '--port', str(config['port']),
            '--t-end', '20000', '--dt-out', str(1/30), '--time-scale', '1', '--realtime',
            '--future-horizon', '0', '--tcp-delivery', 'display', '--rail-grouping', 'single-v1',
        ]))
    finally:
        log.close()


async def serve(config):
    h2.setup(config)
    from aiohttp import web
    from cde2.dashboard.__main__ import _broadcast_with_grouping
    from cde2.dashboard.feed import StreamCommandChannel, _read_jsonl_socket
    from cde2.dashboard.server import DashboardServer
    from cde2.streams.rail_table import RailTable
    from cde2.streams.rails import source_gravity_constant
    from maneuver_preview import plan
    scratch = Path(config['scratch'])
    os.environ.update(CDE2_DATA_ROOT=str(scratch/'data'), CDE2_PREDICTION_RAIL_CACHE='0')
    table = RailTable(Path(config['rail']))
    assert table.descriptor.to_dict()['sha256'] == config['rail_sha256']
    earth = next(i for i, b in enumerate(table.bodies) if b['body_id'] == 'earth')
    from cde2.maneuvers.model import Units
    units = Units.from_metadata(table.header)
    raw_plan = plan(False)
    raw_plan['scene_frame'] = units.frame
    raw_plan['segments'][0]['start_s'] = 1 if config['preflight'] else 20
    fixture = {'plan': raw_plan, 'ship_index': table.body_count, 'earth_index': earth,
               'meters_per_unit': units.meters_per_unit}
    velocity = math.sqrt(6.67430e-11*table.bodies[earth]['mass_kg']/7e6)/units.meters_per_unit
    table.close()
    dashboard = DashboardServer()
    dashboard._loop = asyncio.get_running_loop()
    channel = StreamCommandChannel()
    logs = {name: open(scratch/(name+'.jsonl'), 'x', buffering=65536)
            for name in ('feed', 'commands', 'resources')}
    latest, reader_errors = {}, []
    # Keeping only the latest state avoids retaining prediction arrays in the harness.
    grouping = _broadcast_with_grouping(dashboard, source_gravity_constant(table))
    def broadcast(packet):
        began = time.monotonic()
        if packet.get('type') == 'init':
            latest['create_bodies'] = packet
        elif packet.get('type') == 'state':
            latest['snapshot'] = {'time': packet['t']}
        elif packet.get('type') in {'maneuver_state', 'runtime_timing'}:
            latest[packet['type']] = packet
        grouping(packet)
        ended = time.monotonic()
        value = packet.get('preview') or packet.get('reference') or {}
        logs['feed'].write(json.dumps({'at': began, 'end': ended, 'type': packet.get('type'),
            'sim_time': packet.get('t'), 'authority': packet.get('authoritative_time_s'),
            'request_id': packet.get('request_id'), 'ok': packet.get('ok'), 'code': packet.get('code'),
            'purpose': packet.get('purpose'), 'edit_revision': packet.get('edit_revision'),
            'trajectory': packet.get('trajectory'), 'timings_ms': value.get('timings_ms'),
            'complete': value.get('complete'), 'points': len(value.get('times_s', [])),
            'connected': packet.get('connected'),
            'crafts': packet.get('crafts'), 'event': packet if packet.get('type') == 'maneuver_event' else None})+'\n')
    def command(packet):
        name = packet.get('command')
        if name == 'future_settings':
            return False  # The sentinel intentionally excludes background future trails.
        if name == 'runtime_timing' and packet.get('paused') is True and latest.get('measuring'):
            raise ValueError('Sentinel must remain running')
        if name in {'maneuver.save', 'maneuver.load', 'maneuver.abort', 'runtime_seek'}:
            raise ValueError('Outside the sentinel sequence')
        logs['commands'].write(json.dumps({'at': time.monotonic(), 'packet': packet})+'\n')
        return channel.send(packet)
    dashboard.set_command_handler(command)
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    listener.settimeout(35)
    config = {**config, 'port': listener.getsockname()[1]}
    child_log = open(scratch/'streamer.stderr.log', 'x')
    child = subprocess.Popen([sys.executable, __file__, '--stream'], stdin=subprocess.PIPE,
        stdout=child_log, stderr=child_log, text=True, env={**os.environ, 'PYTHONPATH': ''})
    child.stdin.write(json.dumps(config)+'\n')
    child.stdin.close()
    connection, reader, jolt, resource_task, runner = None, None, None, None, None
    jolt_log = None
    try:
        connection, _ = await asyncio.to_thread(listener.accept)
        connection.settimeout(None)
        channel.attach(connection)
        def read():
            nonlocal connection
            # Match the production TCP server's parser and reconnect baseline.
            while child.poll() is None:
                current = connection
                try:
                    _read_jsonl_socket(current, broadcast)
                except (OSError, ValueError) as exc:
                    if child.poll() is None:
                        reader_errors.append(repr(exc))
                finally:
                    channel.detach(current)
                    current.close()
                    broadcast({'type': 'stream_delivery', 'connected': False})
                while child.poll() is None:
                    try:
                        connection, _ = listener.accept()
                        connection.settimeout(None)
                        channel.attach(connection)
                        break
                    except socket.timeout:
                        continue
                    except OSError:
                        return
        reader = threading.Thread(target=read, daemon=True)
        listener.settimeout(.5)
        reader.start()
        async def until(predicate, timeout=30):
            end = time.monotonic()+timeout
            while not predicate():
                if child.poll() is not None or time.monotonic() > end:
                    raise RuntimeError('Streamer readiness failed; see streamer.stderr.log')
                await asyncio.sleep(.02)
        await until(lambda: 'create_bodies' in latest)
        channel.send({'command': 'runtime_timing', 'paused': True})
        await until(lambda: latest.get('runtime_timing', {}).get('paused'))
        channel.send({'command': 'add_body', 'body_id': 'ship', 'display_name': 'Sentinel ship', 'group': 'ship',
            'frame_body_id': 'earth', 'frame_mode': 'body', 'frame_idx': earth,
            'x': 7e6/units.meters_per_unit, 'y': 0, 'z': 0, 'vx': 0, 'vy': velocity, 'vz': 0,
            'radius': 10000/units.meters_per_unit, 'dry_mass_kg': 850, 'fuel_mass_kg': 100})
        await until(lambda: 'ship' in latest['create_bodies'].get('maneuver_capabilities', {}).get('target_ids', []))
        async def fixture_handler(_):
            return web.json_response(fixture)
        async def status(_):
            return web.json_response({'now': time.monotonic(), 'snapshot_time': latest.get('snapshot', {}).get('time'),
                'state': latest.get('maneuver_state'), 'timing': latest.get('runtime_timing'),
                'reader_errors': reader_errors, 'streamer_pid': child.pid,
                'streamer_exit': child.poll(),
                'jolt_pid': jolt.pid if jolt else None, 'jolt_exit': jolt.poll() if jolt else None})
        async def start(_):
            nonlocal jolt, jolt_log
            if latest.get('measuring'):
                raise web.HTTPConflict(text='Already started')
            jolt_log = open(scratch/'jolt.stdout.log', 'x')
            jolt_args = [str(Path(config['installation'])/'bin/JoltConsumer'), '--rails', config['rail'],
                '--physics-dt', str(1/60), '--time-scale', '1', '--duration', str(config['duration_s']+2),
                '--position-scale', '1e-11', '--radius-scale', '1e-11', '--origin-body', 'earth',
                '--timing-log', str(scratch/'jolt-timing.csv')]
            jolt = subprocess.Popen(jolt_args, stdout=jolt_log, stderr=jolt_log)
            # Wait for its validated Rail and timing header before the measured interval.
            deadline = time.monotonic()+30
            while not (scratch/'jolt.stdout.log').stat().st_size:
                if jolt.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('Jolt readiness failed')
                await asyncio.sleep(.02)
            marker = {'at': time.monotonic(), 'sim_time': latest['snapshot']['time'], 'jolt_args': jolt_args}
            latest['measuring'] = True
            channel.send({'command': 'runtime_timing', 'paused': False})
            await until(lambda: latest.get('runtime_timing', {}).get('paused') is False)
            marker['unpaused_ack_at'] = time.monotonic()
            write_json(scratch/'start.json', marker)
            return web.json_response(marker)
        async def index(_):
            return web.FileResponse(Path(config['installation'])/'frontend/index.html')
        app = web.Application()
        app.router.add_get('/ws', dashboard._ws_handler)
        app.router.add_get('/bench/fixture', fixture_handler)
        app.router.add_get('/bench/status', status)
        app.router.add_post('/bench/start', start)
        app.router.add_get('/static/', index)
        app.router.add_static('/static', Path(config['installation'])/'frontend')
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        async def resource_samples():
            while True:
                descendants = [child.pid]
                for pid in list(descendants):
                    with contextlib.suppress(FileNotFoundError):
                        descendants.extend(int(p) for p in Path(f'/proc/{pid}/task/{pid}/children').read_text().split())
                logs['resources'].write(json.dumps({'at': time.monotonic(),
                    'streamer_tree': [resources(pid) for pid in set(descendants)],
                    'dashboard': resources(os.getpid()), 'jolt': resources(jolt.pid) if jolt else None})+'\n')
                await asyncio.sleep(1)
        resource_task = asyncio.create_task(resource_samples())
        print(json.dumps({'url': f'http://127.0.0.1:{runner.addresses[0][1]}'}), flush=True)
        await asyncio.to_thread(sys.stdin.read)
    finally:
        latest['measuring'] = False
        if resource_task:
            resource_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await resource_task
        if jolt and jolt.poll() is None:
            try:
                await asyncio.wait_for(asyncio.to_thread(jolt.wait), 5)
            except TimeoutError:
                jolt.terminate()
                await asyncio.to_thread(jolt.wait, 10)
        if child.poll() is None:
            child.terminate()
        await asyncio.to_thread(child.wait, 15)
        if connection:
            channel.detach(connection)
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            connection.close()
        if reader:
            await asyncio.to_thread(reader.join, 3)
        listener.close()
        for client in list(dashboard.clients):
            await client.close()
        if runner:
            await runner.cleanup()
        for log in logs.values():
            log.close()
        child_log.close()
        if jolt_log:
            jolt_log.close()
        write_json(scratch/'cleanup.json', {'streamer_exit': child.returncode,
            'jolt_exit': jolt.returncode if jolt else None, 'reader_errors': reader_errors,
            'reader_stopped': reader is None or not reader.is_alive(), 'last_state': latest.get('maneuver_state')})
        if child.returncode != 0 or jolt is not None and jolt.returncode != 0:
            raise RuntimeError('Owned runtime exited unsuccessfully; see cleanup.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installation', type=Path, required=True)
    parser.add_argument('--rail', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--preflight', action='store_true', help='80-second fixture check, never formal evidence')
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT):
        parser.error('Evidence must be outside source')
    output.mkdir(parents=True, exist_ok=False)
    identity = browser_base.verify(args.installation)[0]
    config = {'installation': identity['path'], 'rail': str(args.rail.resolve()), 'rail_sha256': p1.digest(args.rail),
        'scratch': str(output), 'python': sys.executable, 'preflight': args.preflight,
        'duration_s': 80 if args.preflight else 300}
    registration = {'schema': 'cde2.running-sentinel.v2', 'installation': identity, **config,
        'budgets': {'authority_window_ms': 50, 'jolt_step_ms': 1000/60, 'output_period_ms': 1000/30,
            'telemetry_age_ms': 100, 'ordinary_latest_ms': 250, 'ordinary_settle_ms': 1000,
            'large_preview_ms': 5000},
        'sequence_wall_s': [1, 4, 8, 12, 50, 60, 75, 80] if args.preflight
                           else [10, 30, 55, 85, 115, 155, 190, 220, 280, 300],
        'ordinary_gestures_ms': [250, 1000], 'input_hz': 30, 'pressure_gap_ms': 33,
        'output_samples': [256, 8192], 'physics': 'native IAS15 / single-v1 / Jolt 60 Hz / scale 1',
        'dynamic_ships': 1, 'background_future_trails': False, 'tcp_delivery': 'display',
        'jolt_threads': 'hardware default', 'jolt_duration_s': config['duration_s']+2,
        'scope': 'independent production Rail JSONL authority and Jolt Rail-mode collision chain; no maneuver-to-Jolt bridge',
        'stop': 'One completed formal sentinel, retain all failures; diagnose before any scheduler candidate.',
        'scripts': {p.name: p1.digest(p) for p in (Path(__file__), Path(__file__).with_suffix('.mjs'),
            Path(__file__).with_name('orbital_browser_observer.mjs'), Path(h2.__file__),
            Path(browser_base.__file__), Path(p1.__file__), Path(__file__).with_name('orbital_rail_lifecycle.py'))},
        'environment': {'platform': platform.platform(), 'affinity': sorted(os.sched_getaffinity(0)),
            'threads': {k: os.environ.get(k) for k in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS')}}}
    write_json(output/'registration.json', registration)
    run = subprocess.run(['node', str(Path(__file__).with_suffix('.mjs'))], input=json.dumps(config),
                         text=True, capture_output=True, timeout=config['duration_s']+180)
    (output/'stdout.log').write_text(run.stdout)
    (output/'stderr.log').write_text(run.stderr)
    write_json(output/'exit.json', {'exit': run.returncode})
    print(json.dumps({'output': str(output), 'exit': run.returncode}), flush=True)
    if run.returncode:
        raise RuntimeError(run.stderr[-6000:])


if __name__ == '__main__':
    if '--stream' in sys.argv:
        stream(json.loads(sys.stdin.readline()))
    elif '--serve' in sys.argv:
        asyncio.run(serve(json.loads(sys.stdin.readline())))
    else:
        main()
