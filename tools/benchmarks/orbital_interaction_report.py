"""Offline phase/resource summaries; never substitutes GC data for raw guards."""
from __future__ import annotations

import argparse
import tempfile
from collections import Counter
import json
from pathlib import Path

from orbital_rail_lifecycle_report import stats, request_identity


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def analyze(report):
    output = {'mode': report['mode'], 'runs': [], 'pairs': [], 'resource_failures': []}
    for run in report['runs']:
        assert run['exit'] == 0 and run['result']['cleanup']['code'] == 0
        result = run['result']
        assert not result['errors'] and not result['service_stderr']
        assert result['trace']['connections'] == 1
        assert not any(c['packet']['command'] in ('maneuver.commit', 'maneuver.update') for c in result['trace']['commands'])
        service = read(Path(run['evidence_dir'])/'service.json')
        assert not service['cache_files'] and all(r.get('exited') for r in service['events'][-1]['resource'])
        worker_resources = [r['server']['resource'] for r in result['rows']]
        for event in service['events']: worker_resources.extend(event.get('resource', []))
        worker_peaks = {key: max((r.get(key, 0) for r in worker_resources), default=0)
            for key in ('Rss_kib', 'Pss_kib', 'VmHWM_kib', 'fds')}
        assert all(worker_peaks[key] <= 768*1024 for key in ('Rss_kib', 'Pss_kib', 'VmHWM_kib'))
        assert worker_peaks['fds'] <= 64
        service_drain = next(e['service_resource']['Rss_kib'] for e in service['events'] if e['kind'] == 'drain')
        assert service_drain <= 1536*1024
        trace = result['trace']
        ids = [r['request']['request_id'] for r in trace['rows']]
        assert len(ids) == len(set(ids)), 'A retired request must be exported exactly once'
        sent = {c['packet']['request_id'] for c in trace['commands']
                if c['packet']['command'] in ('maneuver.preview', 'maneuver.reference')}
        remaining = result['observer']['final']['rows']
        assert len(sent-set(ids)) == remaining, 'Unexplained loss of browser observations'
        rows = result['rows']
        for row in rows:
            assert row['raw']['request']['request_id'] in ids
            assert row['server']['complete'] and row['raw']['display']['complete']
            assert row['raw']['display']['revision'] == row['raw']['display']['displayed_revision'] == row['raw']['request']['edit_revision']
        phases = {}
        for kind in dict.fromkeys(r['kind'] for r in rows):
            selected = [r for r in rows if r['kind'] == kind]
            phases[kind] = {metric: stats([r['metrics_ms'][metric] for r in selected])
                for metric in ('dispatch', 'first_frame', 'full_frame', 'dispatch_first_frame', 'request_full_frame')}
            phases[kind]['actual_purposes'] = dict(Counter(r['raw']['request']['purpose'] for r in selected))
            segments = {'dispatch_to_first_data': [], 'first_data_to_first_geometry': [], 'first_geometry_to_raf': [],
                'input_since_anchor_dispatch': [], 'input_since_anchor_full_frame': []}
            for row in selected:
                raw = row['raw']
                first = next(m for m in raw['main'] if m.get('kind') in ('chunk', 'final'))
                segments['dispatch_to_first_data'].append(first['at']-raw['sent'])
                segments['first_data_to_first_geometry'].append(raw['first_geometry']-first['at'])
                segments['first_geometry_to_raf'].append(raw['first_frame']-raw['first_geometry'])
                phase = row.get('phase_input', {})
                for field, key in (('anchor_sent', 'input_since_anchor_dispatch'), ('anchor_full_frame', 'input_since_anchor_full_frame')):
                    if phase.get(field) is not None: segments[key].append(phase['at']-phase[field])
            phases[kind]['same_request_segments_ms'] = {k: stats(v) for k, v in segments.items() if v}
        resources = []
        for item in result.get('browser_resources', []):
            metrics = {m['name']: m['value'] for m in item['metrics']['metrics']}
            value = {'phase': item['phase'], 'heap_mib': metrics['JSHeapUsedSize']/1024**2, 'nodes': item['dom']['nodes']}
            resources.append(value)
            if value['heap_mib'] > 512 or value['nodes'] > 50000:
                output['resource_failures'].append({'run': run['name'], **value})
        memory = []
        for item in result.get('memory_diagnostic', []):
            metrics = {m['name']: m['value'] for m in item['metrics']['metrics']}
            memory.append({'phase': item['phase'], 'heap_mib': metrics['JSHeapUsedSize']/1024**2,
                'nodes': item['dom']['nodes'], 'observer': item['observer']})
        dispatched = [c for c in trace['commands'] if c['packet'].get('purpose') == 'interactive']
        gaps = [b['at']-a['at'] for a, b in zip(dispatched, dispatched[1:])]
        finals = [r for r in trace['rows'] if r['request']['command'] == 'maneuver.preview'
            and any(m.get('kind') == 'final' and m['ok'] for m in r['main'])]
        latest = 0
        for row in finals:
            final = next(m for m in reversed(row['main']) if m.get('kind') == 'final' and m['ok'])
            revisions = [e['revision'] for e in trace['edits'] if e['at'] <= final['end']]
            revisions += [c['packet']['edit_revision'] for c in trace['commands'] if c['at'] <= final['end'] and 'edit_revision' in c['packet']]
            latest += row['request']['edit_revision'] == max(revisions, default=0)
        output['runs'].append({'name': run['name'], 'rounds': run['rounds'], 'observer': run['observer'],
            'samples': len(rows), 'phases': phases, 'resources_ungc': resources, 'memory_diagnostic': memory,
            'worker_peaks': worker_peaks, 'service_drain_rss_mib': service_drain/1024,
            'interactive_dispatch_min_gap_ms': min(gaps, default=None),
            'trace': {'sent': len(sent), 'exported': len(ids), 'remaining': remaining,
                'finals': len(finals), 'latest_finals': latest,
                'interactive_finals_without_frame': sum(r['request'].get('purpose') == 'interactive' and not r.get('first_frame') for r in finals)},
            'observer_max_before_drain': {k: max((b['before'][k] for b in result['observer']['batches']), default=0)
                for k in ('rows', 'commands', 'edits', 'path_chars')},
            'phase_outcomes': result.get('phase_outcomes', [])})
    for left, right in zip(report['runs'][::2], report['runs'][1::2]):
        a = {(r['kind'], r['index']): r for r in left['result']['rows']}
        b = {(r['kind'], r['index']): r for r in right['result']['rows']}
        equal = paths = 0
        differing = []
        for key in sorted(a.keys() | b.keys()):
            x, y = a.get(key), b.get(key)
            if x is None or y is None or request_identity(x['raw']['request']) != request_identity(y['raw']['request']):
                differing.append({'key': key, 'reason': 'request_or_purpose_differs'}); continue
            if x['server']['fingerprint'] != y['server']['fingerprint']:
                differing.append({'key': key, 'reason': 'physical_fingerprint'}); continue
            equal += 1
            paths += x['raw']['path_sha256'] == y['raw']['path_sha256']
        output['pairs'].append({'left': left['name'], 'right': right['name'], 'physical_equal': equal,
            'paths_equal': paths, 'different_or_unpaired': differing})
    failures = {f['run'] for f in output['resource_failures'] if 'bounded' in f['run']}
    output['bounded_default_repeatedly_exceeds'] = len(failures) >= 2
    return output


def heap_summary(path):
    # Import only for heap analysis; normal report summaries need no NumPy tables.
    from orbital_heap_snapshot import summarize
    with tempfile.TemporaryDirectory(prefix='cde2-heap-') as scratch:
        return summarize(path, Path(scratch))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--heap', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if bool(args.report) == bool(args.heap): parser.error('Choose exactly one report or heap snapshot')
    value = analyze(read(args.report)) if args.report else heap_summary(args.heap)
    with args.output.open('x', encoding='utf-8') as out:
        json.dump(value, out, indent=2)


if __name__ == '__main__':
    main()
