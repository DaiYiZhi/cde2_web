"""Offline summary of a frozen running sentinel; never retries a measurement."""
from __future__ import annotations

import argparse
from bisect import bisect_right
import csv
import json
import math
from pathlib import Path
import statistics


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def distribution(values, budget=None):
    values = sorted(float(value) for value in values)
    if not values:
        return {'n': 0}
    if not all(math.isfinite(value) for value in values):
        raise ValueError('Non-finite timing evidence')
    return {'n': len(values), 'min': values[0], 'p50': statistics.median(values),
            'p95_nearest_rank': values[math.ceil(len(values)*.95)-1], 'max': values[-1],
            **({'budget': budget, 'over_budget': sum(value > budget for value in values)} if budget is not None else {})}


def summarize(root):
    registration, browser, cleanup, start = (read(root/name) for name in
        ('registration.json', 'result.json', 'cleanup.json', 'start.json'))
    begin, end = start['at'], browser['end']['now']
    authority = [row for row in lines(root/'authority.jsonl') if begin <= row['at'] <= end]
    feed = [row for row in lines(root/'feed.jsonl') if begin <= row['at'] <= end]
    steps = [row for row in authority if row['kind'] == 'advance' and row['after'] > row['before']]
    gaps = [dict(before=a['begin'], after=b['begin'], elapsed_ms=(b['begin']-a['begin'])*1000)
            for a, b in zip(steps, steps[1:])]
    native = [{key: float(value) for key, value in row.items()}
              for row in csv.DictReader((root/'jolt-timing.csv').open())]
    native = [row for row in native if begin <= row['begin_monotonic_s'] <= row['end_monotonic_s'] <= end]
    assert all(0 <= row['physics_ms'] <= row['work_ms'] for row in native), 'Invalid nested Jolt timings'
    clock = min(browser['clock_samples'], key=lambda row: row['after']-row['before'])
    offset = clock['server_monotonic']-(clock['before']+clock['after'])/2000
    frames = [row for batch in lines(root/'telemetry.jsonl') for row in batch
              if begin <= row['at']/1000+offset <= end]
    emitted = {}
    for row in authority:
        if row['kind'] == 'sink_write' and row['type'] == 'snapshot':
            emitted.setdefault(round(row['sim_time'], 9), []).append(row['begin'])
    ages, lags = [], []
    for row in frames:
        observed = row['at']/1000+offset
        sent = emitted.get(round(row['sim_time'], 9), [])
        index = bisect_right(sent, observed)-1
        if index >= 0:
            ages.append((observed-sent[index])*1000)
        lags.append(((observed-begin)-(row['sim_time']-start['sim_time']))*1000)
    workers = {row['worker']['pid'] for row in authority if row.get('worker') and row['worker']['pid'] is not None}
    samples = browser['samples']
    ordinary = [row for row in samples if row['kind'].startswith(('ordinary_', 'short_', 'final_'))]
    failures = [row for row in authority if row['kind'] == 'tcp_failure' and not row['already_broken']]
    resources = browser['resources']
    peak_heap = max(row['heap_bytes'] for row in resources)/2**20
    peak_dom = max(row['nodes'] for row in resources)
    costs = {}
    for kind in ('service_handle', 'service_poll', 'sink_write'):
        rows = [row for row in authority if row['kind'] == kind]
        costs[kind] = distribution((row['elapsed_ms'] for row in rows), 50)
    longest = max(gaps, key=lambda row: row['elapsed_ms']) if gaps else None
    gap_work = sorted((row for row in authority if 'elapsed_ms' in row and longest
                       and row.get('begin', -1) >= longest['before'] and row.get('end', math.inf) <= longest['after']),
                      key=lambda row: row['elapsed_ms'], reverse=True)[:8]
    latest = [row['latest_ms'] for row in ordinary if row.get('latest_ms') is not None]
    settle = [row['settle_ms'] for row in ordinary if row.get('settle_ms') is not None]
    craft = next((row for row in browser['end']['state']['crafts'] if row['body_id'] == 'ship'), None)
    valid = (not registration['preflight'] and end-begin >= 300 and cleanup['streamer_exit'] == 0
             and cleanup['jolt_exit'] == 0 and cleanup['reader_stopped']
             and browser['helper_exit']['code'] == 0 and not browser.get('failure')
             and len(ordinary) == 7 and len(native) >= 17900)
    return {
        'schema': 'cde2.running-sentinel.summary.v1', 'valid_completed_formal': valid,
        'installation': registration['installation'], 'elapsed_wall_s': end-begin,
        'simulation_advance_s': browser['end']['snapshot_time']-start['sim_time'],
        'scope': registration['scope'], 'budgets': registration['budgets'],
        'authority_advance_transaction_ms': distribution((row['elapsed_ms'] for row in steps), 50),
        'authority_transaction_interval_ms': distribution((row['elapsed_ms'] for row in gaps), 50),
        'authority_longest_interval': longest, 'work_within_longest_interval': gap_work,
        'service_costs_ms': costs,
        'jolt_work_ms': distribution((row['work_ms'] for row in native), 1000/60),
        'jolt_physics_ms': distribution(row['physics_ms'] for row in native),
        'jolt_step_interval_ms': distribution(((b['begin_monotonic_s']-a['begin_monotonic_s'])*1000
                                             for a, b in zip(native, native[1:])), 1000/60),
        'telemetry_emit_to_main_ms': distribution(ages, 100),
        'telemetry_nominal_progress_lag_ms': distribution(lags, 100),
        'clock_offset_s': offset, 'clock_uncertainty_ms': (clock['after']-clock['before'])/2,
        'telemetry_frame_count': len(frames), 'telemetry_matched_emit_count': len(ages),
        'ordinary_latest_ms': distribution(latest, 250), 'ordinary_settle_ms': distribution(settle, 1000),
        'ordinary_outcomes': [{key: row.get(key) for key in ('kind', 'latest_ms', 'settle_ms', 'failure')}
                              | {'final_is_latest': row.get('row', {}).get('final_is_latest')}
                              for row in ordinary],
        'pressure_and_large': [row for row in samples if row['kind'] in {'pressure_33ms', 'large_8192'}],
        'tcp_failures': failures, 'tcp_reconnections_in_window': sum(row['type'] == 'stream_delivery' and row['connected'] is True for row in feed),
        'browser_websocket_connections': browser['connections'], 'prediction_worker_pids': sorted(workers),
        'prediction_worker_rebuilds': max(0, len(workers)-1),
        'browser_sampled_max_heap_mib': peak_heap, 'browser_sampled_max_dom': peak_dom,
        'browser_raw_caps_pass': peak_heap <= 512 and peak_dom <= 50000,
        'confirmation': browser['confirm'], 'final_craft': craft,
        'execution_completed': bool(craft and craft['status'] == 'completed' and craft['fuel_mass_kg'] < 100),
        'cleanup': cleanup, 'browser_errors': browser['errors'],
        'interpretation': [
            'IAS15 is adaptive. 50 ms is the production authority control window, not an internal integrator step.',
            'Jolt physics_ms is included in work_ms. Service and sink intervals also overlap; do not add them.',
            'Intervals include pacing, scheduling and diagnostic logging. Compute duration excludes logging after each call.',
            'Telemetry transport age pairs the same simulation timestamp with its source write; nominal lag includes resume alignment.',
            'Missing/timeout previews remain failures; they are not replaced with a 30-second latency sample.',
            'One short diagnostic is not an optimization A/B or accuracy/stability certification.',
        ],
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    summary = summarize(args.evidence)
    destination = args.evidence/'summary.json'
    if destination.exists():
        raise SystemExit('Summary exists; preserve prior analyses and use a new named output explicitly')
    destination.write_text(json.dumps(summary, indent=2, allow_nan=False))
    print(json.dumps({'summary': str(destination), 'valid_completed_formal': summary['valid_completed_formal']}))
