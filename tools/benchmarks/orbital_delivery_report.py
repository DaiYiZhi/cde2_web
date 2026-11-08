"""Offline analysis of the frozen, same-request large-delivery experiment."""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
from pathlib import Path

from orbital_rail_lifecycle_report import stats, request_identity, PRIMES

VERSIONS = ('baseline', 'candidate')
METRICS = ('first_frame', 'full_frame', 'first_geometry', 'full_geometry', 'server_complete')


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def summarize(report):
    result = {}
    for version in report['installations']:
        rows = [row for run in report['runs'] if run['version'] == version for row in run['result']['rows']]
        result[version] = {kind: {metric: stats([row['metrics_ms'][metric] for row in rows if row['kind'] == kind])
            for metric in METRICS} for kind in dict.fromkeys(row['kind'] for row in rows)}
    return result


def analyze(report_path, registration_path):
    import numpy as np
    report, frozen = read(report_path), read(registration_path)
    assert not report['diagnostic'] and not report['cpu_profile'] and report['rail_cache'] is False
    assert report['blocks'] == frozen['blocks'] == 8 and report['repeats'] == frozen['repeats'] == 25
    assert report['rail_sha256'] == frozen['rail_sha256']
    assert frozen['baseline_runtime'] in report['installations']['baseline']['path']
    runs = {(r['block'], r['version']): r for r in report['runs']}
    assert len(runs) == 16
    assert len({json.dumps(r['result']['browser'], sort_keys=True) for r in runs.values()}) == 1
    failures, paired, paths = [], 0, 0
    for block in range(8):
        assert [r['version'] for r in report['runs'] if r['block'] == block] == list(VERSIONS)[::1 if block % 2 == 0 else -1]
        a, b = (runs[block, version] for version in VERSIONS)
        assert a['exit'] == b['exit'] == 0
        assert len(a['result']['rows']) == len(b['result']['rows']) == 226
        for x, y in zip(a['result']['rows'], b['result']['rows']):
            for label, same in (
                ('scenario', (x['kind'], x['index']) == (y['kind'], y['index'])),
                ('request', request_identity(x['raw']['request']) == request_identity(y['raw']['request'])),
                ('fp64_and_metadata', x['server']['fingerprint'] == y['server']['fingerprint']),
                ('projected_path', x['raw']['path_sha256'] == y['raw']['path_sha256']),
            ):
                if not same:
                    failures.append({'check': label, 'block': block, 'kind': x['kind'], 'index': x['index']})
            paired += 1
            paths += x['raw']['path_sha256'] == y['raw']['path_sha256']
    kinds = list(dict.fromkeys(r['kind'] for r in runs[0, 'baseline']['result']['rows']))
    rng = np.random.default_rng(20261018)
    selected = rng.integers(0, 8, (2000, 8))
    comparisons = []
    for kind in kinds:
        grouped = {v: [[r for r in runs[b, v]['result']['rows'] if r['kind'] == kind] for b in range(8)] for v in VERSIONS}
        assert all(len(block) == (1 if kind == 'first_confirm' else 25) for blocks in grouped.values() for block in blocks)
        metrics = {}
        for metric in METRICS:
            values = {v: [[r['metrics_ms'][metric] for r in block] for block in grouped[v]] for v in VERSIONS}
            totals = {v: stats([x for block in values[v] for x in block]) for v in VERSIONS}
            ratios = {q: totals['candidate'][q]/totals['baseline'][q] for q in ('p50', 'p95', 'max')}
            intervals = {}
            if metric in ('first_frame', 'full_frame'):
                draws = {q: [] for q in ('p50', 'p95')}
                for indices in selected:
                    draw = {v: stats([x for i in indices for x in values[v][i]]) for v in VERSIONS}
                    for q in draws:
                        draws[q].append(draw['candidate'][q]/draw['baseline'][q])
                intervals = {q: np.quantile(draws[q], [.025, .975]).tolist() for q in draws}
            metrics[metric] = {'ms': totals, 'ratios': ratios, 'ratio_block_bootstrap_95': intervals,
                'blocks': {v: [stats(block) for block in values[v]] for v in VERSIONS}}
            if kind not in PRIMES and metric in ('first_frame', 'full_frame'):
                primary = kind in frozen['primary'] and metric == 'full_frame'
                for q in ('p50', 'p95'):
                    limit = frozen['primary_full_'+q+'_ratio_max'] if primary else frozen['other_first_full_p50_p95_ratio_max']
                    if ratios[q] > limit:
                        failures.append({'check': 'relative_guard', 'kind': kind, 'metric': metric,
                            'quantile': q, 'ratio': ratios[q], 'limit': limit})
                cap = frozen['baseline_freeze'][kind][metric]['absolute_p95_cap']
                if totals['candidate']['p95'] > cap:
                    failures.append({'check': 'absolute_guard', 'kind': kind, 'metric': metric,
                        'value_ms': totals['candidate']['p95'], 'limit_ms': cap})
        layers = {}
        for key in ('restoration', 'integration', 'total', 'queue'):
            layers[key] = {v: stats([r['server']['timings_ms'][key] for block in grouped[v] for r in block]) for v in VERSIONS}
        for key in ('broadcast_cpu_ms', 'poll_cpu_ms'):
            layers[key+'_wall_not_cpu'] = {v: stats([r['server'][key] for block in grouped[v] for r in block]) for v in VERSIONS}
        comparisons.append({'kind': kind, 'priming_only': kind in PRIMES, 'metrics': metrics, 'nested_layers_ms': layers})

    checks = []
    for (block, version), run in runs.items():
        result = run['result']
        service = read(Path(run['evidence_dir'])/'service.json')
        assert result['cleanup']['code'] == 0 and not result['errors'] and not result['service_stderr']
        assert result['trace']['connections'] == 1 and all(r.get('exited') for r in service['events'][-1]['resource'])
        assert service['cache_files'] == []
        assert not any(c['packet']['command'] in ('maneuver.commit', 'maneuver.update') for c in result['trace']['commands'])
        for row in result['rows']:
            server, raw = row['server'], row['raw']
            assert server['complete'] and raw['display']['complete']
            assert raw['display']['revision'] == raw['display']['displayed_revision'] == raw['request']['edit_revision']
            assert server['points'] == (8192 if row['kind'].startswith('large_') else 64 if row['kind'] == 'interactive' else 256)
            if row['kind'] == 'interactive':
                assert raw['request']['purpose'] == 'interactive' and not raw['display']['can_confirm']
            else:
                assert not raw['display']['stale'] and raw['request']['purpose'] == 'confirm'
            if row['kind'] in ('hot_reintegrate', 'large_reintegrate'):
                assert server['timings_ms']['integration'] > 0 and not server['trajectory_cache_hit']
            if row['kind'] in ('trajectory_hit', 'large_hit'):
                assert server['timings_ms']['integration'] == 0 and server['trajectory_cache_hit']
        resources = [r['server']['resource'] for r in result['rows']]
        for event in service['events']:
            resources.extend(event.get('resource', []))
        peaks = {k: max((r.get(k, 0) for r in resources), default=0) for k in ('Rss_kib', 'Pss_kib', 'VmHWM_kib', 'fds')}
        limits = frozen['resource_limits']
        assert all(peaks[k] <= limits['worker_rss_pss_hwm_mib']*1024 for k in ('Rss_kib', 'Pss_kib', 'VmHWM_kib'))
        assert peaks['fds'] <= limits['worker_fds']
        parent = next(e['service_resource'] for e in service['events'] if e['kind'] == 'drain')
        assert parent['Rss_kib'] <= limits['service_rss_mib']*1024
        browser_violations = []
        for resource in result['browser_resources']:
            metrics = {m['name']: m['value'] for m in resource['metrics']['metrics']}
            for key, value, limit in (
                ('js_heap_bytes', metrics['JSHeapUsedSize'], limits['browser_js_heap_mib']*1024**2),
                ('dom_nodes', resource['dom']['nodes'], limits['browser_dom_nodes']),
            ):
                if value > limit:
                    violation = {'check': 'browser_resource', 'version': version, 'block': block,
                        'phase': resource['phase'], 'metric': key, 'value': value, 'limit': limit}
                    browser_violations.append(violation)
                    if version == 'candidate':
                        failures.append(violation)
        completed = latest = 0
        for row in result['trace']['rows']:
            if row['request']['command'] != 'maneuver.preview':
                continue
            finals = [m for m in row['main'] if m.get('kind') == 'final' and m['ok']]
            if not finals:
                continue
            completed += 1
            at = finals[-1]['end']
            revisions = [e['revision'] for e in result['trace']['edits'] if e['at'] <= at]
            revisions += [c['packet']['edit_revision'] for c in result['trace']['commands'] if c['at'] <= at and 'edit_revision' in c['packet']]
            latest += row['request']['edit_revision'] == max(revisions, default=0)
        codes = collections.Counter(e.get('code') for e in service['events'] if e['kind'] == 'terminal' and not e['ok'])
        assert set(codes) <= {'preview_superseded'}
        checks.append({'block': block, 'version': version, 'samples': len(result['rows']),
            'worker_peak': peaks, 'service_drain': parent, 'browser_resources': result['browser_resources'],
            'browser_resource_violations': browser_violations,
            'workers_closed': len(service['events'][-1]['resource']), 'latest_visible_captures': len(result['rows']),
            'completed_previews': completed, 'latest_at_receipt': latest, 'latest_final_ratio': latest/completed,
            'terminal_error_codes': dict(codes)})
    return {'schema': 'cde2.delivery-analysis.v1', 'report': str(report_path), 'registration': str(registration_path),
        'registration_sha256': hashlib.sha256(Path(registration_path).read_bytes()).hexdigest(),
        'paired_requests': paired, 'equal_projected_paths': paths, 'frozen_gate_passed': not failures,
        'failures': failures, 'comparisons': comparisons, 'run_checks': checks,
        'limits': ['Fixed snapshot / headless Chromium / next rAF is a rendering opportunity, not physical display completion',
                   'Nested service, worker, main and rendering intervals must not be added',
                   'First confirm follows the initial reference; it is not a cold-start geometry measurement',
                   'Resource boundary samples and VmHWM are not a long-duration leak certificate']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--registration', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.report, args.registration) if args.registration else summarize(read(args.report))
    with args.output.open('x') as out:
        json.dump(result, out, indent=2, allow_nan=False)
    print(json.dumps({k: result[k] for k in ('paired_requests', 'equal_projected_paths', 'frozen_gate_passed', 'failures') if k in result}, indent=2))
