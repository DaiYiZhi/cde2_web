"""Plan 0.2: phase diagnostics and independently collected browser ownership.

Use the documented managed WSL exec entry, explicit immutable installations,
adopted Rail and external output. No product configuration or flight commands.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

import orbital_h2_browser as browser_base
import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-installation', type=Path, required=True)
    parser.add_argument('--candidate-installation', type=Path)
    parser.add_argument('--rail', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--mode', choices=('phases', 'resources'), required=True)
    parser.add_argument('--blocks', type=int, default=2)
    parser.add_argument('--repeats', type=int, default=6)
    parser.add_argument('--stages', type=int, nargs='+', default=[5, 25, 50])
    parser.add_argument('--snapshot-before-release', action='store_true',
                        help='Separate ownership run; snapshot GC precedes release, never a raw resource guard')
    args = parser.parse_args()
    if not 1 <= args.blocks <= 8 or not 1 <= args.repeats <= 25:
        parser.error('Use 1..8 blocks and 1..25 phase repeats')
    if any(n not in (5, 25, 50) for n in args.stages):
        parser.error('Resource stages are frozen at 5/25/50 independent rounds')
    if args.mode == 'resources' and args.candidate_installation:
        parser.error('Resource attribution uses the current default only')
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT):
        parser.error('Evidence must be outside the managed source shadow')
    output.mkdir(parents=True, exist_ok=False)
    identities = {'baseline': browser_base.verify(args.baseline_installation)[0]}
    if args.candidate_installation:
        identities['candidate'] = browser_base.verify(args.candidate_installation)[0]
    report = {'schema': 'cde2.orbital-interaction.v1', 'mode': args.mode,
        'installations': identities, 'rail': str(args.rail), 'rail_sha256': p1.digest(args.rail),
        'rail_cache': False, 'blocks': args.blocks, 'repeats': args.repeats,
        'stages': args.stages, 'snapshot_before_release': args.snapshot_before_release,
        'resource_limits': {'js_heap_mib': 512, 'dom_nodes': 50000,
            'worker_rss_pss_hwm_mib': 768, 'worker_fds': 64, 'service_rss_mib': 1536},
        'scripts': {p.name: p1.digest(p) for p in Path(__file__).parent.glob('orbital_*.py')}
            | {p.name: p1.digest(p) for p in Path(__file__).parent.glob('orbital_*.mjs')},
        'environment': {'platform': platform.platform(), 'affinity': sorted(os.sched_getaffinity(0)),
            'threads': {k: os.environ.get(k) for k in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS')}},
        'runs': []}
    (output/'registration.json').write_text(json.dumps(report, indent=2))
    if args.mode == 'phases':
        runs = [(f'{block:02d}-{version}', block, version, 'bounded', args.repeats)
            for block in range(args.blocks) for version in list(identities)[::1 if block % 2 == 0 else -1]]
    else:
        runs = [(f'{count:02d}-{observer}', block, 'baseline', observer, count)
            for block, count in enumerate(args.stages)
            for observer in ('legacy', 'bounded')[::1 if block % 2 == 0 else -1]]
    for name, block, version, observer, count in runs:
        scratch = output/name
        scratch.mkdir()
        config = {'installation': identities[version]['path'], 'rail': str(args.rail),
            'rail_sha256': report['rail_sha256'], 'scratch': str(scratch), 'python': sys.executable,
            'cache_root': str(ROOT.parent/'diagnostics'/output.name/name/'rail-cache'),
            'diagnostic': False, 'delivery_diagnostic': args.mode == 'phases', 'cpu_profile': False,
            'repeats': count, 'large_repeats': count, 'recovery_repeats': 0,
            'mode': args.mode, 'observer': observer, 'snapshot_before_release': args.snapshot_before_release}
        (scratch/'config.json').write_text(json.dumps(config, indent=2))
        run = subprocess.run(['node', str(Path(__file__).with_name('orbital_delivery.mjs'))],
            input=json.dumps(config), text=True, capture_output=True, timeout=300+count*90)
        (scratch/'stdout.log').write_text(run.stdout)
        (scratch/'stderr.log').write_text(run.stderr)
        result_path = scratch/'result.json'
        report['runs'].append({'name': name, 'block': block, 'version': version,
            'observer': observer, 'rounds': count, 'exit': run.returncode, 'evidence_dir': str(scratch),
            'result': json.loads(result_path.read_text()) if result_path.exists() else None})
        (output/'report.json').write_text(json.dumps(report, indent=2))
        print(json.dumps({'name': name, 'exit': run.returncode}), flush=True)
        if run.returncode:
            raise RuntimeError(run.stderr[-6000:])


if __name__ == '__main__':
    main()
