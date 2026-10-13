"""Freeze pre-P5 P0 workloads using a verified immutable installation."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

import orbital_p1 as p1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installation', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if args.output.exists() or not args.output.resolve().is_relative_to(root/'temp/reports'):
        parser.error('Use a new managed temp/reports report')
    identity = p1.verify_installation(args.installation)
    profile = json.loads(p1.PROFILE.read_text())
    report = {'schema': 'cde2.orbital-p5-baseline.v1', 'installation': identity,
              'profile_sha256': p1.digest(p1.PROFILE),
              'source_manifest_sha256': p1.digest(root.parent/'source-manifest.json'),
              'machine': {'platform': platform.platform(), 'affinity': sorted(os.sched_getaffinity(0))},
              'cases': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for spec in profile['cases']:
        config = {'installation': identity['path'], 'spec': spec, 'repeats': 20}
        child = subprocess.run([sys.executable, str(Path(__file__).with_name('orbital_p3.py')), '--measure'],
                               input=json.dumps(config), capture_output=True, text=True,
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
