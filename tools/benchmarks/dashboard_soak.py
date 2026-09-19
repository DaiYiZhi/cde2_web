"""Read-only Rail/enrichment/JSON longevity diagnostic through managed WSL.

Runs accelerated output frames and periodic predictions against a specified
Rail. Reports independent windows, not an average that conceals later slowdown.
Does not launch/alter the user's runtime or model dynamic spacecraft/browser work.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
from pathlib import Path
import time

from maneuver_preview import distribution


def rss_kib() -> int:
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1])
    raise RuntimeError('Linux resident memory measurement unavailable')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rail', type=Path, required=True)
    parser.add_argument('--flight-core', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--frames', type=int, default=12000)
    parser.add_argument('--window', type=int, default=2000)
    parser.add_argument('--dt', type=float, default=120.0)
    args = parser.parse_args()
    if args.frames < 1 or args.window < 1 or args.dt <= 0:
        parser.error('frames, window and dt must be positive')
    os.environ['CDE2_FLIGHT_CORE'] = str(args.flight_core.resolve(strict=True))
    from cde2.dashboard.__main__ import _broadcast_with_grouping
    from cde2.dashboard.feed import dispatch_packet
    from cde2.dashboard.server import DashboardServer
    from cde2.streams.rails import RailTable, create_packet, future_trails_packet, parse_args, snapshot_packet
    stream_args = parse_args(['--input', str(args.rail), '--future-horizon', '86400',
                              '--future-samples', '720', '--future-max-points', '24000'])
    table = RailTable(args.rail)
    server = DashboardServer()
    enrich = _broadcast_with_grouping(server, 1.0)
    windows = []
    frame_times, future_times = [], []
    try:
        dispatch_packet(create_packet(table, stream_args), enrich)
        for index in range(args.frames):
            t = min(index * args.dt, table.header['duration_seconds'])
            start = time.perf_counter()
            dispatch_packet(snapshot_packet(table, table.sample(t), t, stream_args), enrich)
            frame_times.append((time.perf_counter() - start) * 1000)
            if index % 30 == 0:
                start = time.perf_counter()
                future = future_trails_packet(table, t, stream_args)
                if future is not None:
                    dispatch_packet(future, enrich)
                future_times.append((time.perf_counter() - start) * 1000)
            if (index + 1) % args.window == 0 or index + 1 == args.frames:
                gc.collect()
                row = {'frame': index + 1, 'sim_time_s': t, 'rss_kib': rss_kib(),
                       'frame_ms': distribution(frame_times),
                       'future_ms': distribution(future_times) if future_times else None}
                windows.append(row)
                print(json.dumps(row), flush=True)
                frame_times.clear()
                future_times.clear()
        report = {'scope': __doc__, 'bodies': table.body_count, 'frames': args.frames, 'windows': windows}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    finally:
        table.close()


if __name__ == '__main__':
    main()
