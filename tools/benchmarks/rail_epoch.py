"""Bounded Rail + dynamically created spacecraft timing diagnostic (managed WSL)."""
from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import struct
import tempfile
import time

from maneuver_preview import distribution


def synthetic_rail(path: Path, epoch: float, end: float) -> None:
    # Translating Earth, with identical relative initial states at each epoch.
    # Hourly samples cover the full experiment, including 1e8 seconds.
    dt = 3600.0
    count = math.ceil(end / dt) + 1
    header = {"frame_count": count, "body_count": 1, "sample_dt_seconds": dt,
              "duration_seconds": (count - 1) * dt,
              "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"},
              "bodies": [{"body_id": "earth", "mass_kg": 5.972168e24, "radius": 6371000}]}
    encoded = json.dumps(header).encode()
    with path.open('wb') as output:
        output.write(b'CDE2TRK1' + struct.pack('<I', len(encoded)) + encoded)
        for i in range(count):
            output.write(struct.pack('<6d', 1.5e11, (i * dt - epoch) * 30000, 0, 0, 30000, 0))


def measure(connection, spec, rail_path, steps, crafts, future):
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.service import ManeuverService
    from cde2.streams.native_maneuvers import rail_snapshot
    from cde2.streams.rails import RailTable, RailDrivenReboundRuntime, apply_add_body_command, parse_args
    epoch, dt_out = spec
    try:
        with tempfile.TemporaryDirectory(prefix='rail-epoch-') as scratch:
            path = Path(rail_path) if rail_path else Path(scratch) / 'linear.trk'
            if not rail_path:
                synthetic_rail(path, epoch, epoch + steps * dt_out + 86400)
            table = RailTable(path)
            args = parse_args(['--input', str(path)])
            units = Units.from_metadata(table.header)
            args._maneuver_flight = None
            bodies = []
            args._maneuver_service = ManeuverService(lambda: args._maneuver_flight,
                end_time=float(table.header['duration_seconds']), snapshot=lambda: rail_snapshot(args, table, bodies))
            index = next(i for i, b in enumerate(table.bodies) if b['body_id'].lower() == 'earth')
            mass = table.bodies[index]['mass_kg']
            states = table.sample(epoch)
            for i in range(crafts):
                radius = 7e6 + i * 1e5
                angle = i * 2 * math.pi / crafts
                speed = math.sqrt(6.6743e-11 * mass / radius)
                assert apply_add_body_command(table, args, {
                    'type': 'command', 'command': 'add_body', 'body_id': f'ship_{i}',
                    'frame_idx': index, 'frame_mode': 'relative',
                    'x': radius * math.cos(angle) / units.meters_per_unit,
                    'y': radius * math.sin(angle) / units.meters_per_unit,
                    'vx': -speed * math.sin(angle) / units.meters_per_unit,
                    'vy': speed * math.cos(angle) / units.meters_per_unit,
                }, epoch, states, bodies)
            runtime = RailDrivenReboundRuntime(table, args, bodies, epoch)
            timings, calls, increments, windows = [], [], [], []
            for i in range(steps):
                before = runtime.native.calls
                before_steps = runtime.sim.steps_done
                start = time.perf_counter()
                runtime.advance(bodies, epoch + (i + 1) * dt_out)
                timings.append((time.perf_counter() - start) * 1000)
                calls.append(runtime.native.calls - before)
                increments.append(runtime.sim.steps_done - before_steps)
                progress = {'progress': i + 1, 't': runtime.sim.t, 'ms': timings[-1], 'dt': runtime.sim.dt,
                            'force_calls': calls[-1], 'steps': increments[-1]}
                if (i + 1) % 1000 == 0 or i + 1 == steps:
                    window = {'t': runtime.sim.t, 'integration_ms': distribution(timings[-1000:]),
                              'force_calls_mean': sum(calls[-1000:]) / len(calls[-1000:]), 'dt': runtime.sim.dt}
                    windows.append(window)
                    progress['window'] = window
                connection.send(progress)
            result = {'integration_ms': distribution(timings), 'force_calls_total': sum(calls),
                      'steps_total': sum(increments), 'windows': windows,
                      'next_dt': runtime.sim.dt, 'iterations_exceeded': runtime.sim.ri_ias15._iterations_max_exceeded,
                      'rail_duration': table.header['duration_seconds'], 'rail_bodies': table.body_count,
                      'within_rail_coverage': epoch + steps * dt_out <= table.header['duration_seconds']}
            if future:
                from cde2.maneuvers.preview import calculate
                start = time.perf_counter()
                try:
                    preview = calculate(rail_snapshot(args, table, bodies),
                                        {'horizon_s': 86400., 'samples': 720, 'end_time_s': table.header['duration_seconds']})
                    result['future_points'] = len(preview['times_s'])
                except Exception as exc:
                    result['future_error'] = f'{type(exc).__name__}: {exc}'
                result['future_ms'] = (time.perf_counter() - start) * 1000
            connection.send({'result': result})
            args._maneuver_service.close(wait=True)
            table.close()
    except Exception as exc:
        connection.send({'error': f'{type(exc).__name__}: {exc}'})
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rail', type=Path)
    parser.add_argument('--flight-core', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--epochs', default='0,1000000,100000000')
    parser.add_argument('--dt-out', default='120')
    parser.add_argument('--steps', type=int, default=8)
    parser.add_argument('--crafts', type=int, default=3)
    parser.add_argument('--timeout', type=float, default=15)
    parser.add_argument('--future', action='store_true')
    args = parser.parse_args()
    epochs = list(map(float, args.epochs.split(',')))
    intervals = list(map(float, args.dt_out.split(',')))
    if args.steps <= 0 or args.crafts <= 0 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('steps, crafts and timeout must be positive')
    if any(not math.isfinite(t) or t < 0 for t in epochs) or any(not math.isfinite(dt) or dt <= 0 for dt in intervals):
        parser.error('epochs must be finite and nonnegative; dt-out must be finite and positive')
    os.environ['CDE2_FLIGHT_CORE'] = str(args.flight_core.resolve(strict=True))
    ctx = mp.get_context('spawn')
    rows = []
    for epoch in epochs:
        for dt in intervals:
            receive, send = ctx.Pipe(duplex=False)
            child = ctx.Process(target=measure, args=(send, (epoch, dt), str(args.rail) if args.rail else None,
                                                    args.steps, args.crafts, args.future))
            child.start()
            send.close()
            row = {'epoch': epoch, 'dt_out': dt, 'crafts': args.crafts, 'rail': str(args.rail) if args.rail else 'synthetic'}
            deadline = time.monotonic() + args.timeout
            try:
                while time.monotonic() < deadline:
                    if receive.poll(min(.1, max(0, deadline - time.monotonic()))):
                        update = receive.recv()
                        if 'progress' in update:
                            row['last_progress'] = update
                        else:
                            row.update(update)
                            break
                else:
                    row['error'] = 'wall deadline exceeded'
            except EOFError:
                row['error'] = 'child exited without result'
            finally:
                child.join(timeout=.2)
                if child.is_alive():
                    child.terminate()
                    child.join(timeout=3)
                receive.close()
            rows.append(row)
            print(json.dumps(row), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
