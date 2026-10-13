"""P5 frozen P0 comparison: sequential grouping first, bounded lanes second.

Run through managed WSL. Baseline installation/report are immutable; every
candidate policy is explicit. No timing here claims browser/network speed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

import orbital_p1 as p1
import orbital_p3 as p3


def measure(config):
    installation = Path(config['installation'])
    sys.path.insert(0, str(installation/'python'))
    os.environ['CDE2_FLIGHT_CORE'] = str(installation/'python/cde2/maneuvers/libcde2_flight_core.so')
    os.environ['CDE2_RAIL_GROUP_WORKERS'] = str(config.get('workers', 1))
    import orbital_p0 as p0
    original = p0.fixture
    def fixture(*args, **kwargs):
        initial, snapshot = original(*args, **kwargs)
        if snapshot.get('rail') and config.get('grouped'):
            snapshot['rail_grouping'] = 'rail-dependencies-v1'
        return initial, snapshot
    p0.fixture = fixture
    p3.measure(config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-installation', type=Path, required=True)
    parser.add_argument('--candidate-installation', type=Path, required=True)
    parser.add_argument('--baseline-report', type=Path, required=True)
    parser.add_argument('--baseline-sha256', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--case', action='append')
    parser.add_argument('--workers', type=int, choices=(1, 2, 4), default=1)
    args = parser.parse_args()
    if args.repeats < 20 or args.output.exists() or not args.output.resolve().is_relative_to(p1.ROOT/'temp/reports'):
        parser.error('Use 20+ repetitions and a new managed temp/reports report')
    if p1.digest(args.baseline_report) != args.baseline_sha256:
        parser.error('Frozen baseline report digest mismatch')
    frozen = json.loads(args.baseline_report.read_text())
    if frozen['profile_sha256'] != p1.digest(p1.PROFILE):
        parser.error('P0 profile changed')
    identities = {'baseline': p1.verify_installation(args.baseline_installation),
                  'candidate': p1.verify_installation(args.candidate_installation)}
    if identities['baseline'] != frozen['installation']:
        parser.error('Baseline is not the frozen pre-change installation')
    profile = json.loads(p1.PROFILE.read_text())
    specs = [s for s in profile['cases'] if not args.case or s['id'] in args.case]
    if not specs or args.case and set(args.case)-{s['id'] for s in specs}:
        parser.error('Unknown workload')
    report = {'schema': 'cde2.orbital-p5.v1', 'installations': identities,
              'profile_sha256': p1.digest(p1.PROFILE), 'baseline_report_sha256': args.baseline_sha256,
              'code_sha256': {name: p1.digest(Path(__file__).with_name(name)) for name in
                             ('orbital_p5.py', 'orbital_p0.py', 'orbital_p1.py', 'orbital_p3.py')},
              'source_manifest_sha256': p1.digest(p1.ROOT.parent/'source-manifest.json'),
              'machine': {'platform': platform.platform(), 'python': platform.python_version(),
                          'affinity': sorted(os.sched_getaffinity(0))},
              'workers': args.workers, 'subset': bool(args.case), 'runs': [], 'accuracy': [], 'comparisons': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        args.output.write_text(json.dumps(report, indent=2)+'\n')
    for round_index in range(2):
        for index, spec in enumerate(specs):
            states = {}
            for version in (('baseline', 'candidate') if (round_index+index)%2 == 0 else ('candidate', 'baseline')):
                config = {'installation': identities[version]['path'], 'spec': spec, 'repeats': args.repeats,
                          'grouped': version == 'candidate', 'workers': args.workers}
                child = subprocess.run([sys.executable, __file__, '--measure'], input=json.dumps(config),
                                       capture_output=True, text=True, timeout=profile['case_deadline_s'], check=True)
                row = json.loads(child.stdout)
                states[version] = row.pop('comparison_states')
                report['runs'].append({'round': round_index, 'version': version, **row})
                save()
                print(json.dumps({'round': round_index, 'version': version, 'case': spec['id'],
                                  'warm': row.get('warm'), 'status': row['status']}), flush=True)
                if row['status'] != 'ok' or row['budget_passed'] is False:
                    raise RuntimeError(row)
            report['accuracy'].append({'round': round_index, 'case': spec['id'],
                                      **p3.accuracy(states['baseline'], states['candidate'])})
    from maneuver_preview import distribution
    limits = profile['performance']
    for spec in specs:
        name = spec['id']
        rows = [row for row in report['runs'] if row['spec']['id'] == name]
        stats = {version: distribution([run['complete_ms'] for row in rows if row['version'] == version
                                        for run in row['runs']]) for version in identities}
        before, after = stats['baseline'], stats['candidate']
        base = next(row for row in frozen['cases'] if row['spec']['id'] == name)
        median = after['median_ms']/before['median_ms']
        p95 = after['p95_ms']/before['p95_ms']
        passed = after['p95_ms'] <= base['frozen_p95_ceiling_ms']
        if name in limits['phases']['P5']:
            passed &= median <= limits['median_ratio_max'] and p95 <= limits['p95_ratio_max']
            passed &= after['median_ms'] <= base['warm']['median_ms']
        if name in limits['light_cases']:
            passed &= median <= limits['light_ratio_max'] and p95 <= limits['light_ratio_max']
        report['comparisons'].append({'case': name, **stats, 'median_ratio': median, 'p95_ratio': p95,
            'frozen_p95_ceiling_ms': base['frozen_p95_ceiling_ms'], 'passed': bool(passed),
            'noise_after_two_rounds': any(value['p95_ms']/value['median_ms'] > 1.25 for value in stats.values())})
    report['passed'] = all(row['passed'] for row in report['comparisons'])
    save()
    print(json.dumps({'comparisons': report['comparisons'], 'passed': report['passed'], 'sha256': p1.digest(args.output)}))
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    if sys.argv[1:] == ['--measure']:
        measure(json.load(sys.stdin))
    else:
        main()
