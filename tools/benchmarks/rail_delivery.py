"""Measure an isolated real Rail -> Dashboard -> WebSocket stream in managed WSL.

Uses read-only Rail input and ephemeral loopback ports/data. No Operator settings
or existing runtime processes are changed. Browser rendering is not measured.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import closing
import json
import hashlib
import platform
import math
import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

from aiohttp import ClientSession, WSMsgType, web

from maneuver_preview import distribution
from cde2.dashboard.__main__ import _broadcast_with_grouping
from cde2.dashboard.feed import StreamCommandChannel, dispatch_packet
from cde2.dashboard.server import DashboardServer
from cde2.maneuvers.model import Units
from cde2.runtime.future_wire import binary_payload_length
from cde2.streams.rails import RailTable


async def measure(args, epoch, samples):
    channel = StreamCommandChannel()
    dashboard = DashboardServer(command_handler=channel.send)
    dashboard._loop = asyncio.get_running_loop()
    broadcast = _broadcast_with_grouping(dashboard, 6.6743e-11)
    app = web.Application()
    app.router.add_get('/ws', dashboard._ws_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', 0).start()
    records = queue.Queue(maxsize=64)
    measured = False
    dispatch_ms, payload_bytes, raw_times = defaultdict(list), defaultdict(list), []
    failures = []
    latest_time = [0.0]

    def reader(connection):
        try:
            with connection.makefile('rb') as stream:
                for line in stream:
                    start = time.perf_counter()
                    size = binary_payload_length(line.rstrip(b'\n'))
                    if size is not None:
                        packet = stream.read(size)
                        if len(packet) != size:
                            raise ValueError('Truncated future packet')
                        kind = 'future_trails_binary'
                        broadcast(packet)
                    else:
                        packet = json.loads(line)
                        kind = packet['type']
                        dispatch_packet(packet, broadcast)
                    if kind == 'snapshot':
                        latest_time[0] = packet['time']
                    end = time.perf_counter()
                    if measured:
                        dispatch_ms[kind].append((end - start) * 1000)
                        payload_bytes[kind].append(size if size is not None else len(line))
                        if kind == 'snapshot':
                            raw_times.append((end, packet['time']))
                    if kind in {'create_bodies', 'runtime_timing', 'runtime_seek'}:
                        records.put(packet, timeout=5)
        except (OSError, ValueError, queue.Full) as exc:
            failures.append(str(exc))

    async def receive(predicate):
        def wait():
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    packet = records.get(timeout=.1)
                except queue.Empty:
                    continue
                if predicate(packet):
                    return packet
            raise TimeoutError('Rail control response not received')
        return await asyncio.to_thread(wait)

    def send(command, **fields):
        if not channel.send({'type': 'command', 'target': 'streamer', 'command': command, **fields}):
            raise RuntimeError('Streamer command delivery failed')

    connection, process, thread = None, None, None
    ws_times = []
    ws_packets = defaultdict(int)
    try:
        with tempfile.TemporaryDirectory(prefix='rail-delivery-') as scratch, socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            listener.settimeout(20)
            with (Path(scratch) / 'stderr.log').open('w+') as stderr:
                env = dict(os.environ, CDE2_DATA_ROOT=str(Path(scratch) / 'data'))
                process = subprocess.Popen([
                    sys.executable, '-m', 'cde2.streams.rails', '--input', str(args.rail),
                    '--mode', 'tcp', '--host', '127.0.0.1', '--port', str(listener.getsockname()[1]),
                    '--t-end', str(args.duration), '--dt-out', str(args.time_scale / args.hz),
                    '--time-scale', str(args.time_scale), '--realtime', '--future-horizon', '0',
                    '--future-wire-format', args.wire_format, '--tcp-delivery', args.tcp_delivery,
                ], env=env, stdout=subprocess.DEVNULL, stderr=stderr, start_new_session=True)
                try:
                    connection, _ = await asyncio.to_thread(listener.accept)
                    channel.attach(connection)
                    thread = threading.Thread(target=reader, args=(connection,), daemon=True)
                    thread.start()
                    await receive(lambda p: p['type'] == 'create_bodies')
                    send('runtime_timing', paused=True)
                    await receive(lambda p: p['type'] == 'runtime_timing' and p.get('paused'))
                    send('runtime_seek', target_time=max(epoch, latest_time[0]), pause_after=True)
                    seek = await receive(lambda p: p['type'] == 'runtime_seek')
                    if not seek['ok']:
                        raise RuntimeError(str(seek))
                    for i in range(args.crafts):
                        r, a = 7e6 + i * 1e5, i * 2 * math.pi / args.crafts
                        v = math.sqrt(6.6743e-11 * args.earth_mass / r)
                        send('add_body', body_id=f'ship_{i}', frame_idx=args.earth_index, frame_mode='relative',
                             x=r * math.cos(a) / args.meters_per_unit, y=r * math.sin(a) / args.meters_per_unit,
                             vx=-v * math.sin(a) / args.meters_per_unit, vy=v * math.cos(a) / args.meters_per_unit)
                    await receive(lambda p: p['type'] == 'create_bodies' and len(p['bodies']) == args.bodies + args.crafts)
                    async with ClientSession() as http:
                        async with http.ws_connect(f'http://127.0.0.1:{runner.addresses[0][1]}/ws', max_msg_size=64 << 20) as ws:
                            send('future_settings', future_horizon=args.horizon if samples else 0,
                                 future_samples=max(2, samples), future_max_points=args.max_points, future_every=3600)
                            send('runtime_timing', paused=False)
                            start = time.perf_counter()
                            measured = True
                            while time.perf_counter() - start < args.seconds:
                                try:
                                    message = await asyncio.wait_for(ws.receive(), timeout=2)
                                except asyncio.TimeoutError:
                                    continue
                                if message.type == WSMsgType.BINARY:
                                    ws_packets['future_trails_binary'] += 1
                                    continue
                                if message.type != WSMsgType.TEXT:
                                    raise RuntimeError(f'Unexpected WebSocket message: {message.type}')
                                packet = json.loads(message.data)
                                ws_packets[packet['type']] += 1
                                if packet['type'] == 'state':
                                    ws_times.append((time.perf_counter(), packet['t']))
                            measured = False
                finally:
                    if process.poll() is None:
                        process.send_signal(signal.SIGINT)
                    try:
                        await asyncio.to_thread(process.wait, timeout=8)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        await asyncio.to_thread(process.wait, timeout=5)
                    # The process group was created solely for this diagnostic.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    stderr.flush()
                    stderr.seek(0)
                    stderr_tail = stderr.read()[-2000:]
    finally:
        if connection is not None:
            channel.detach(connection)
            connection.close()
        if thread is not None:
            await asyncio.to_thread(thread.join, timeout=2)
        await runner.cleanup()

    def intervals(values):
        # The initial cached state can repeat once on connect; only count movement.
        advancing = [value for i, value in enumerate(values) if i == 0 or value[1] != values[i - 1][1]]
        gaps = [(b[0] - a[0]) * 1000 for a, b in zip(advancing, advancing[1:])]
        return {'states': len(advancing), 'gap_ms': distribution(gaps) if gaps else None,
                'first_t': advancing[0][1] if advancing else None, 'last_t': advancing[-1][1] if advancing else None}

    return {'epoch': epoch, 'time_scale': args.time_scale, 'requested_hz': args.hz, 'samples': samples, 'horizon': args.horizon,
            'wire_format': args.wire_format, 'tcp_delivery': args.tcp_delivery,
            'max_points': args.max_points, 'raw': intervals(raw_times), 'websocket': intervals(ws_times),
            'ws_packets': dict(ws_packets), 'dispatch_ms': {k: distribution(v) for k, v in dispatch_ms.items()},
            'payload_bytes_max': {k: max(v) for k, v in payload_bytes.items()}, 'failures': failures,
            'stderr_tail': stderr_tail}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rail', required=True, type=Path)
    parser.add_argument('--flight-core', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--epochs', default='0,10000000')
    parser.add_argument('--samples', default='0,720,8192')
    parser.add_argument('--time-scale', type=float, default=1e6)
    parser.add_argument('--horizon', type=float, default=86400)
    parser.add_argument('--max-points', type=int, default=24000)
    parser.add_argument('--crafts', type=int, default=3)
    parser.add_argument('--seconds', type=float, default=6)
    parser.add_argument('--wire-format', choices=('json', 'auto'), default='auto')
    parser.add_argument('--hz', type=int, choices=(10, 30, 60), default=30)
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--tcp-delivery', choices=('reliable', 'display'), default='reliable',
                        help='Streamer TCP contract; Operator-managed Dashboard chains use display')
    args = parser.parse_args()
    epochs, samples = list(map(float, args.epochs.split(','))), list(map(int, args.samples.split(',')))
    if not all(math.isfinite(v) and v > 0 for v in [args.seconds, args.time_scale, args.horizon]) or args.crafts < 1:
        parser.error('seconds, time-scale, horizon and crafts must be positive and finite')
    if any(n < 0 or n > 8192 for n in samples) or not 0 <= args.max_points <= 500000:
        parser.error('samples must be between 0 and 8192; max-points between 0 and 500000')
    if args.repeats < 20:
        parser.error('at least 20 warm windows are required')
    os.environ['CDE2_FLIGHT_CORE'] = str(args.flight_core.resolve(strict=True))
    with closing(RailTable(args.rail)) as table:
        args.duration, args.bodies = float(table.header['duration_seconds']), table.body_count
        args.earth_index = next(i for i, b in enumerate(table.bodies) if b['body_id'].lower() == 'earth')
        args.earth_mass = table.bodies[args.earth_index]['mass_kg']
        args.meters_per_unit = Units.from_metadata(table.header).meters_per_unit
    if any(not math.isfinite(t) or t < 0 or t + args.seconds * args.time_scale >= args.duration for t in epochs):
        parser.error('each epoch and measurement interval must stay inside Rail coverage')
    rows = []
    for epoch in epochs:
        for count in samples:
            for repeat in range(args.repeats + 1):
                result = await measure(args, epoch, count)
                result.update(repetition=repeat, cold=(repeat == 0))
                rows.append(result)
                print(json.dumps(result), flush=True)
    def sha(path):
        value = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024*1024), b''):
                value.update(block)
        return value.hexdigest()
    report = {'schema': 'cde2.rail-delivery-baseline.v1', 'rows': rows,
              'rail_sha256': sha(args.rail), 'library_sha256': sha(args.flight_core),
              'script_sha256': sha(Path(__file__)), 'platform': platform.platform(),
              'scope': 'Rail with dynamic craft -> real TCP -> Dashboard -> WebSocket; no browser render or isolated socket-wait attribution',
              'window_semantics': 'Each window starts a fresh owned producer. First window is cold; later windows warm OS/import caches, not persistent producer state.',
              'actual_output': 'Use observed raw/websocket states and payload bytes; requested Hz is not achieved Hz.'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    asyncio.run(main())
