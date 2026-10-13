"""Freeze the pre-P4 immutable installation before changing runtime code."""
import argparse
import json
from pathlib import Path
import platform
import os
import subprocess
import sys

import orbital_p1 as p1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installation', type=Path, required=True)
    parser.add_argument('--rail', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if args.output.exists() or not args.output.resolve().is_relative_to(root/'temp/reports'):
        parser.error('Use a new managed temp/reports report')
    identity = p1.verify_installation(args.installation)
    profile = json.loads(p1.PROFILE.read_text())
    report = {'schema': 'cde2.orbital-p4-baseline.v1', 'installation': identity,
              'profile_sha256': p1.digest(p1.PROFILE),
              'p4_profile_sha256': p1.digest(Path(__file__).with_name('orbital_p4.json')),
              'rail_sha256': p1.digest(args.rail), 'rail': str(args.rail.resolve()),
              'source_manifest_sha256': p1.digest(root.parent/'source-manifest.json'),
              'machine': {'platform': platform.platform(), 'affinity': sorted(os.sched_getaffinity(0))},
              'cases': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for spec in [*profile['cases'], profile['adopted_rail_case']]:
        config = {'installation': identity['path'], 'spec': spec, 'repeats': 20,
                  'rail': str(args.rail) if spec['id'] == 'adopted-earth' else None}
        command = [sys.executable, str(Path(__file__).with_name('orbital_p3.py')), '--measure']
        child = subprocess.run(command, input=json.dumps(config), capture_output=True, text=True,
                               timeout=profile['case_deadline_s'], check=True)
        row = json.loads(child.stdout)
        report['cases'].append(row)
        args.output.write_text(json.dumps(report, indent=2)+'\n')
        print(json.dumps({'case': spec['id'], 'status': row['status'], 'warm': row.get('warm')}), flush=True)
        if row['status'] != 'ok' or row['budget_passed'] is False:
            raise RuntimeError(row)
    print(json.dumps({'report_sha256': p1.digest(args.output)}))


if __name__ == '__main__':
    main()
