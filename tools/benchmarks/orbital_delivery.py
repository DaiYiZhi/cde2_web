"""Frozen Hermite large-trajectory delivery experiment through managed WSL.

Reuses the production lifecycle service and scene; never adopts Rails, commits
maneuvers, modifies installations, or enables the experimental Rail cache.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

import orbital_rail_lifecycle as lifecycle
import orbital_h2 as h2
import orbital_h2_browser as browser_base
import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]


async def serve(config):
    os.environ['CDE2_PREDICTION_RAIL_CACHE'] = '0'
    h2.setup(config)
    records = None
    if config['delivery_diagnostic']:
        from cde2.dashboard import server
        from orbital_delivery_probe import install
        records = install(server)
    try:
        await lifecycle.serve(config)
    finally:
        if records is not None:
            Path(config['scratch'], 'delivery-phases.json').write_text(json.dumps(records, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-installation', type=Path, required=True)
    parser.add_argument('--candidate-installation', type=Path)
    parser.add_argument('--rail', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--blocks', type=int, default=1)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--diagnostic', action='store_true')
    parser.add_argument('--cpu-profile', action='store_true')
    args = parser.parse_args()
    if args.cpu_profile and not args.diagnostic:
        parser.error('CPU sampling is diagnostic only')
    if not 1 <= args.blocks <= 8 or not 1 <= args.repeats <= 25:
        parser.error('Use 1..8 blocks and 1..25 repeats')
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT):
        parser.error('Evidence must be outside the managed source shadow')
    output.mkdir(parents=True, exist_ok=False)
    identities = {'baseline': browser_base.verify(args.baseline_installation)[0]}
    if args.candidate_installation:
        identities['candidate'] = browser_base.verify(args.candidate_installation)[0]
    report = {'schema': 'cde2.orbital-delivery.v1', 'installations': identities,
        'rail': str(args.rail), 'rail_sha256': p1.digest(args.rail),
        'diagnostic': args.diagnostic, 'cpu_profile': args.cpu_profile, 'blocks': args.blocks, 'repeats': args.repeats,
        'rail_cache': False,
        'scripts': {p.name: p1.digest(p) for p in (Path(__file__), Path(__file__).with_suffix('.mjs'),
            Path(lifecycle.__file__), Path(__file__).with_name('orbital_delivery_probe.py'),
            Path(__file__).with_name('orbital_browser_observer.mjs'))},
        'environment': {'platform': platform.platform(), 'affinity': sorted(os.sched_getaffinity(0)),
            'threads': {k: os.environ.get(k) for k in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS')}},
        'runs': []}
    (output/'registration.json').write_text(json.dumps(report, indent=2))
    for block in range(args.blocks):
        for version in list(identities)[::1 if block % 2 == 0 else -1]:
            scratch = output/f'{block:02d}-{version}'
            scratch.mkdir()
            config = {'installation': identities[version]['path'], 'rail': str(args.rail),
                'rail_sha256': report['rail_sha256'], 'scratch': str(scratch), 'python': sys.executable,
                'cache_root': str(ROOT.parent/'diagnostics'/output.name/scratch.name/'rail-cache'),
                'diagnostic': False, 'delivery_diagnostic': args.diagnostic,
                'cpu_profile': args.cpu_profile,
                'repeats': args.repeats, 'large_repeats': args.repeats, 'recovery_repeats': 0}
            run = subprocess.run(['node', str(Path(__file__).with_suffix('.mjs'))], input=json.dumps(config),
                text=True, capture_output=True, timeout=180+args.repeats*45)
            (scratch/'stdout.log').write_text(run.stdout)
            (scratch/'stderr.log').write_text(run.stderr)
            result_path = scratch/'result.json'
            report['runs'].append({'block': block, 'version': version, 'exit': run.returncode,
                'evidence_dir': str(scratch), 'result': json.loads(result_path.read_text()) if result_path.exists() else None})
            (output/'report.json').write_text(json.dumps(report, indent=2))
            print(json.dumps({'block': block, 'version': version, 'exit': run.returncode}), flush=True)
            if run.returncode:
                raise RuntimeError(run.stderr[-6000:])


if __name__ == '__main__':
    if '--serve' in sys.argv:
        asyncio.run(serve(json.loads(sys.stdin.readline())))
    else:
        main()
