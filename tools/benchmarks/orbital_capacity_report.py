"""0.4 absolute gates and continuity, derived once from preserved raw evidence."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from orbital_running_report import distribution, lines, read, summarize


def continuity(rows, begin, end, *, at='at', value='sim_time'):
    previous = float('-inf')
    points = [begin]
    for row in rows:
        if row.get(value) is not None and row[value] > previous:
            previous = row[value]
            points.append(row[at])
    points.append(end)
    return distribution(((b-a)*1000 for a, b in zip(points, points[1:])), 100)


def report(root):
    summary = summarize(root)
    browser, start, registration = (read(root/name) for name in ('result.json', 'start.json', 'registration.json'))
    begin, end = start['at'], browser['end']['now']
    authority = [r for r in lines(root/'authority.jsonl') if begin <= r['at'] <= end]
    feed = [r for r in lines(root/'feed.jsonl') if begin <= r['at'] <= end]
    frames = [{**r, 'at': r['at']/1000+summary['clock_offset_s']}
              for batch in lines(root/'telemetry.jsonl') for r in batch
              if begin <= r['at']/1000+summary['clock_offset_s'] <= end]
    states = [r for r in feed if r['type'] == 'state']
    sources = [{**r, 'sim_time': r['sim_time']} for r in authority
               if r['kind'] == 'sink_write' and r['type'] == 'snapshot']
    summary['continuity'] = {'source_count': len(sources), 'feed_state_count': len(states),
        'viewer_frame_count': len(frames), 'viewer_schedule_ms': 50,
        'source_no_new_state_ms': continuity(sources, begin, end),
        'feed_no_new_state_ms': continuity(states, begin, end),
        'viewer_no_new_state_ms': continuity(frames, begin, end),
        'interpretation': 'Counts differ under existing replaceable snapshot coalescing and 50 ms viewer cadence; differences are not inferred packet loss.'}
    capacity = lines(root/'capacity-state.jsonl')
    downstream = [r['downstream'] for r in capacity if r.get('downstream')]
    upstream = [r['upstream'] for r in capacity if r.get('upstream')]
    summary['capacity'] = {'samples': len(downstream),
        'peak_charged_bytes': max((r['peak_bytes'] for r in downstream), default=0),
        'max_messages': max((r['queued_messages'] for r in downstream), default=0),
        'max_observed_reservation_bytes': max((r['reserved_bytes'] for r in downstream), default=0),
        'upstream_pending_bytes': max((r['pending_bytes'] for r in upstream), default=0),
        'upstream_messages': max((r['messages'] for r in upstream), default=0),
        'upstream_errors': sorted({r['error'] for r in upstream if r['error']})}
    summary['capacity']['caps_pass'] = bool(downstream) and all(
        r['pending_bytes']+r['inflight_bytes']+r['reserved_bytes'] <= 64*2**20
        and r['peak_bytes'] <= 64*2**20 and r['queued_messages'] <= 256 for r in downstream)
    resources = lines(root/'resources.jsonl')
    workers = [p for r in resources for p in r['streamer_tree'] if p['pid'] in summary['prediction_worker_pids']]
    services = [p for r in resources for p in [r['dashboard'], *r['streamer_tree']]
                if p['pid'] not in summary['prediction_worker_pids']]
    summary['sampled_resources'] = {
        'worker_max_rss_mib': max((r.get('Rss_kib', 0) for r in workers), default=0)/1024,
        'worker_max_hwm_mib': max((r.get('VmHWM_kib', 0) for r in workers), default=0)/1024,
        'worker_max_fd': max((r.get('fds', 0) for r in workers), default=0),
        'service_max_rss_mib': max((r.get('Rss_kib', 0) for r in services), default=0)/1024}
    large = next(r for r in browser['samples'] if r['kind'] == 'large_8192')
    request_id = large.get('row', {}).get('request', {}).get('request_id')
    packets = [r for r in feed if request_id and r.get('request_id') == request_id and r.get('trajectory')]
    chunks = [r for r in packets if r['trajectory']['kind'] == 'chunk']
    finals = [r for r in packets if r['trajectory']['kind'] == 'final']
    count, ordered = 0, True
    for sequence, packet in enumerate(chunks):
        descriptor = packet['trajectory']
        ordered &= descriptor['sequence'] == sequence and descriptor['start_index'] == count
        count += packet['points']
    ordered &= bool(len(finals) == 1 and finals[0]['trajectory']['sequence'] == len(chunks)
                    and finals[0]['trajectory']['total_points'] == count)
    ordered &= count >= 8192 and large.get('row', {}).get('display', {}).get('points') == count
    ordered &= len({r['trajectory']['generation'] for r in packets}) == 1
    summary['large_delivery'] = {'request_id': request_id, 'failure': large.get('failure'),
        'complete_ms': large.get('settle_ms'), 'chunk_count': len(chunks), 'points': count,
        'ordered_complete': ordered, 'final_is_latest': large.get('row', {}).get('final_is_latest')}
    clean = summary['cleanup']
    valid = bool(not browser.get('failure') and not summary['browser_errors']
        and clean['streamer_exit'] == clean['jolt_exit'] == 0 and clean['reader_stopped']
        and not clean['reader_errors'] and end-begin >= registration['duration_s'])
    limits = summary['sampled_resources']
    checks = {
        'valid_completed_run': valid,
        'large_latest_within_5s': bool(ordered and large.get('row', {}).get('final_is_latest')
            and large.get('settle_ms', float('inf')) <= 5000),
        'authority_compute': summary['authority_advance_transaction_ms'].get('max', float('inf')) <= 50,
        'authority_interval': summary['authority_transaction_interval_ms'].get('max', float('inf')) <= 100,
        'jolt_work': summary['jolt_work_ms'].get('max', float('inf')) <= 1000/60,
        'telemetry_age': summary['telemetry_emit_to_main_ms'].get('max', float('inf')) <= 100
            and summary['telemetry_frame_count'] == summary['telemetry_matched_emit_count'],
        'telemetry_continuity': summary['continuity']['viewer_no_new_state_ms'].get('max', float('inf')) <= 100,
        'ordinary_latest': summary['ordinary_latest_ms'].get('max', float('inf')) <= 250,
        'ordinary_settle': summary['ordinary_settle_ms'].get('max', float('inf')) <= 1000
            and all(r.get('final_is_latest') and not r.get('failure') for r in summary['ordinary_outcomes']),
        'tcp_capacity': summary['capacity']['caps_pass'] and not summary['tcp_failures'],
        'upstream_delivery': not summary['capacity']['upstream_errors'] and summary['prediction_worker_rebuilds'] == 0,
        'sampled_resource_caps': summary['browser_raw_caps_pass'] and limits['worker_max_hwm_mib'] <= 768
            and limits['worker_max_fd'] <= 64 and limits['service_max_rss_mib'] <= 1536,
        'explicit_confirmation_and_execution': summary['confirmation']['sent'] and summary['execution_completed'],
    }
    summary['short_gate'] = {'checks': checks, 'passed': all(checks.values()),
        'failed': [key for key, passed in checks.items() if not passed],
        'relative_small_p50_p95': 'not assessed by one short run',
        '25_round_resources': 'not assessed by one short run',
        'decision': 'eligible for next registered stage' if all(checks.values()) else 'stop expansion; retain failure; no adoption'}
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    value = report(args.evidence)
    destination = args.evidence/'capacity-summary.json'
    with destination.open('x') as output:
        json.dump(value, output, indent=2, allow_nan=False)
    print(json.dumps({'path': str(destination), 'gate': value['short_gate']}))
