"""P4 immutable-installation performance comparison; managed WSL only.

The original P0 workload (including its uncached restoration) remains a separate
compatibility/control measurement. Production-shaped cached predictions compare
equal knots, then the independently accepted accuracy interval if one exists.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import resource
import shutil
import struct
import subprocess
import sys
import time

import orbital_p1 as p1

ROOT=Path(__file__).resolve().parents[2]
PROFILE=Path(__file__).with_suffix('.json')


def stats(values):
    import statistics
    ordered=sorted(values)
    return {'n':len(values),'median_ms':statistics.median(values),
            'p95_ms':ordered[math.ceil(.95*len(values))-1],'max_ms':max(values)}


def synthetic(path,hermite):
    import numpy as np
    dt=60.;times=np.arange(121)*dt;rate=2*math.pi/(27.321661*86400)
    moon=np.column_stack((384400000*np.cos(rate*times),384400000*np.sin(rate*times),times*0,
        -384400000*rate*np.sin(rate*times),384400000*rate*np.cos(rate*times),times*0))
    states=np.stack((np.zeros_like(moon),moon),axis=1)
    header={'schema':'cde2.trajectory_rails.v2' if hermite else 'cde2.trajectory_rails.v1',
        'version':2 if hermite else 1,'interpolation':'hermite-v1' if hermite else 'linear-v1',
        'frame_count':121,'body_count':2,'sample_dt_seconds':dt,'duration_seconds':7200.,
        't_start_seconds':0.,'t_end_seconds':7200.,'units':{'position':'m','velocity':'m/s','mass':'kg','time':'s'},
        'frame':'simulation_inertial','observer':'Earth','abcorr':'NONE','epoch':'2026-05-21 UTC',
        'et_start_seconds_tdb':0.,'source':{'analytic':'Moon circle, R=384400 km, P=27.321661 d'},
        'bodies':[{'body_id':'earth','mass_kg':5.972168e24,'radius':6371000},
                  {'body_id':'moon','mass_kg':7.3457892e22,'radius':1737400}]}
    write(path,header,states.astype('<f8').tobytes(),hermite)


def write(path,header,states,hermite):
    encoded=json.dumps(header,separators=(',',':')).encode()
    data=(b'CDE2TRK2' if hermite else b'CDE2TRK1')+struct.pack('<I',len(encoded))+encoded+states
    if path.exists():
        if p1.digest(path)!=hashlib.sha256(data).hexdigest(): raise ValueError('Fixture changed: '+str(path))
    else: path.write_bytes(data)


def equivalent_knots(source,destination):
    with source.open('rb') as stream:
        if stream.read(8)!=b'CDE2TRK1': raise ValueError('Expected frozen legacy Rail')
        length,=struct.unpack('<I',stream.read(4));header=json.loads(stream.read(length))
        header.update(schema='cde2.trajectory_rails.v2',version=2,interpolation='hermite-v1',
                      t_start_seconds=0.,t_end_seconds=header['duration_seconds'])
        header['units']['time']='s'
        for key,value in {'epoch':'2026-05-21 UTC','et_start_seconds_tdb':0.,'observer':'Earth','abcorr':'NONE',
                          'source':{'benchmark':'constant source, identical saved knots'}}.items():
            header.setdefault(key,value)
        write(destination,header,stream.read(),True)


def measure_target(config):
    # Preserve every P0 input except the explicitly selected file policy. The
    # old immutable program receives only v1; no runtime policy override exists.
    sys.path.insert(0,str(Path(config['installation'])/'python'))
    import orbital_p0 as p0
    import orbital_p3 as p3
    original=p0.fixture
    def fixture(folder,spec,rail_path=None):
        flight,snapshot=original(folder,spec,rail_path)
        if config['hermite']:
            target=folder/'hermite-equivalent.trk'
            equivalent_knots(Path(snapshot['rail']['path']),target)
            snapshot['rail']={**snapshot['rail'],'path':str(target)}
        return flight,snapshot
    p0.fixture=fixture
    p3.measure(config)


def measure(config):
    installation=Path(config['installation'])
    sys.path.insert(0,str(installation/'python'))
    os.environ['CDE2_FLIGHT_CORE']=str(installation/'python/cde2/maneuvers/libcde2_flight_core.so')
    os.environ['CDE2_FLIGHT_BACKEND']='native'
    import numpy as np
    import rebound
    from cde2.streams.rails import RailTable,gravity_sources,source_gravity_constant
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.native import NativeContext
    from cde2.maneuvers.preview import PredictionCache,calculate,restore
    began=time.perf_counter();table=RailTable(Path(config['rail']));load=(time.perf_counter()-began)*1000
    units=Units.from_metadata(table.header)
    center_id='moon' if config['case']=='moon-flyby' else 'earth'
    center=next(i for i,b in enumerate(table.bodies) if b['body_id']==center_id)
    body=table.bodies[center];radius=(float(body['radius'])*units.meters_per_unit+100000) if center_id=='moon' else 7000000
    mu=6.6743e-11*float(body['mass_kg'])
    speed=math.sqrt(2*mu/radius+1000**2) if center_id=='moon' else math.sqrt(mu/radius)
    initial=list(table.sample(0)[center]);initial[0]+=radius/units.meters_per_unit;initial[4]+=speed/units.meters_per_unit
    sim=rebound.Simulation();sim.G=0;sim.integrator='ias15'
    sim.add(x=initial[0],y=initial[1],z=initial[2],vx=initial[3],vy=initial[4],vz=initial[5])
    core=NativeContext(sim);core.configure_rail(table,source_gravity_constant(table),gravity_sources(table),0)
    flight=FlightDynamics(sim,units,{'ship':0},native=core,external_state=core.external_state)
    flight.register('ship',0,850,100)
    snapshot={**flight.snapshot(),'rail':{'path':str(table.path),'softening':0},
              'render_indices':{**{b['body_id']:i for i,b in enumerate(table.bodies)},'ship':table.body_count}}
    if hasattr(table,'descriptor'): snapshot['rail']['descriptor']=table.descriptor.to_dict()
    cache=PredictionCache()
    request={'horizon_s':3600,'samples':256,'required_body_ids':['ship',center_id]}
    def run(diagnostic=False):
        start=time.perf_counter();result=calculate(snapshot,{**request,'_diagnostics':diagnostic},cache=cache)
        return result,(time.perf_counter()-start)*1000
    try:
        cold,cold_ms=run();values=[]
        for _ in range(config['repeats']): values.append(run()[1])
        diagnostic,diagnostic_ms=run(True)
        if p1.physical_digest(cold)!=p1.physical_digest(diagnostic): raise AssertionError('Diagnostics altered physics')
        # Separate opt-in accepted-step attribution; never count instrumentation
        # time in the uninstrumented warm performance distribution.
        measured,reader=restore(snapshot,cache);measured.native.diagnostics();intervals=[]
        for end in range(300,3601,300):
            while measured.sim.t<end:
                measured.advance_to_boundary(end)
                intervals.extend(measured.native.trajectory_intervals().tolist())
        near=[{'begin_s':a,'end_s':b,'dt_s':b-a,'knot_s':math.ceil(a/table.sample_dt)*table.sample_dt}
              for a,b in intervals if math.ceil(a/table.sample_dt)*table.sample_dt<=b]
        # This microbenchmark includes the stable ctypes boundary for both builds.
        times=np.random.default_rng(20260929).uniform(0,3600,10000)
        start=time.perf_counter()
        for t in times: core.rail_sample(float(t))
        cost=(time.perf_counter()-start)*1e6/len(times)
        print(json.dumps({'case':config['case'],'warm':stats(values),'runs_ms':values,'cold_ms':cold_ms,
            'load_ms':load,'rail_bytes':table.path.stat().st_size,'rail_sha256':p1.digest(table.path),
            'interpolation':table.header.get('interpolation'),'dt_s':table.sample_dt,
            'diagnostic_ms':diagnostic_ms,'diagnostics':diagnostic.get('diagnostics'),
            'step_intervals':intervals,'knot_crossing_steps':near,'native':measured.native.metrics(),
            'rail_query_us_including_ctypes':cost,'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            'physical_sha256':p1.physical_digest(cold),'final_states':cold['final_states']},allow_nan=False))
    finally: cache.close();table.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-installation',type=Path,required=True)
    parser.add_argument('--candidate-installation',type=Path,required=True)
    parser.add_argument('--baseline-report',type=Path,required=True)
    parser.add_argument('--baseline-sha256',required=True)
    parser.add_argument('--accuracy-report',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--repeats',type=int,default=20)
    args=parser.parse_args()
    if args.repeats<20 or args.output.exists() or not args.output.resolve().is_relative_to(ROOT/'temp/reports'):
        parser.error('Use a new managed report and at least 20 warm repetitions')
    if p1.digest(args.baseline_report)!=args.baseline_sha256: parser.error('Frozen baseline hash mismatch')
    frozen=json.loads(args.baseline_report.read_text());profile=json.loads(PROFILE.read_text());p0=json.loads(p1.PROFILE.read_text())
    if frozen['p4_profile_sha256']!=p1.digest(PROFILE) or frozen['profile_sha256']!=p1.digest(p1.PROFILE):
        parser.error('Frozen workload changed')
    ids={'baseline':p1.verify_installation(args.baseline_installation),'candidate':p1.verify_installation(args.candidate_installation)}
    if ids['baseline']!=frozen['installation'] or p1.digest(frozen['rail'])!=frozen['rail_sha256']:
        parser.error('Baseline installation or adopted Rail changed')
    directory=ROOT/'temp/ephemeris/tests/orbital-p4-performance';directory.mkdir(parents=True,exist_ok=True)
    # Paired policy measurements use the same Linux-native filesystem. Keep
    # P0 controls at their original adopted path, preserving the frozen setup.
    paired_linear=directory/'adopted-linear.trk'
    if not paired_linear.exists(): shutil.copyfile(frozen['rail'],paired_linear)
    if p1.digest(paired_linear)!=frozen['rail_sha256']: raise ValueError('Paired Rail copy changed')
    synthetic(directory/'linear.trk',False);synthetic(directory/'hermite.trk',True)
    equivalent_knots(Path(frozen['rail']),directory/'adopted-hermite-same-knots.trk')
    report={'schema':'cde2.orbital-p4-performance.v1','installations':ids,'profile_sha256':p1.digest(PROFILE),
        'p0_profile_sha256':p1.digest(p1.PROFILE),'baseline_report_sha256':args.baseline_sha256,
        'script_sha256':p1.digest(__file__),'source_manifest_sha256':p1.digest(ROOT.parent/'source-manifest.json'),
        'machine':{'platform':platform.platform(),'affinity':sorted(os.sched_getaffinity(0))},
        'controls':[],'targets':[],'cached':[],'comparisons':[],'target_comparisons':[],'compatibility_passed':True,
        'paired_storage':{'directory':str(directory),'linear_sha256':p1.digest(paired_linear),
            'note':'Equal-knot and accuracy-qualified pairs use Linux-native storage; original P0 controls retain the adopted path.'},
        'constant_source_note':'rail-near-periapsis remains a constant-source control, not evidence of interpolation benefit.'}
    def save(): args.output.write_text(json.dumps(report,indent=2)+'\n')
    def child(script,config,mode='--measure'):
        result=subprocess.run([sys.executable,str(script),mode],input=json.dumps(config),text=True,capture_output=True,timeout=300)
        if result.returncode: raise RuntimeError(result.stderr or result.stdout)
        return json.loads(result.stdout)
    specs=[*p0['cases'],p0['adopted_rail_case']]
    def controls(round_index,selected):
        for index,spec in enumerate(selected):
            rows={}
            for version in (('baseline','candidate') if (round_index+index)%2==0 else ('candidate','baseline')):
                row=child(Path(__file__).with_name('orbital_p3.py'),{'installation':ids[version]['path'],
                    'spec':spec,'repeats':args.repeats,'rail':frozen['rail'] if spec['id']=='adopted-earth' else None})
                row.pop('comparison_states',None)
                report['controls'].append({'round':round_index,'version':version,**row});rows[version]=row;save()
                print(json.dumps({'phase':'control','round':round_index,'version':version,'case':spec['id'],'warm':row.get('warm')}),flush=True)
                if row['status']!='ok' or row['budget_passed'] is False: raise RuntimeError(row)
            report['compatibility_passed'] &= rows['baseline']['physical_sha256']==rows['candidate']['physical_sha256']
    for round_index in range(2): controls(round_index,specs)
    # Frozen noise rule: repeat both versions before interpreting noisy ratios.
    noisy=[s for s in specs if any(r['spec']['id']==s['id'] and r['warm']['p95_ms']/r['warm']['median_ms']>profile['performance']['noise_ratio'] for r in report['controls'])]
    if noisy:
        for round_index in range(2,4): controls(round_index,noisy)
    for spec in specs:
        rows=[r for r in report['controls'] if r['spec']['id']==spec['id']]
        dist={v:stats([x['complete_ms'] for r in rows if r['version']==v for x in r['runs']]) for v in ids}
        median=dist['candidate']['median_ms']/dist['baseline']['median_ms'];p95=dist['candidate']['p95_ms']/dist['baseline']['p95_ms']
        base=next(r for r in frozen['cases'] if r['spec']['id']==spec['id'])
        passed=dist['candidate']['p95_ms']<=base['frozen_p95_ceiling_ms']
        limits=profile['performance']
        if spec['id'] in limits['light_cases']: passed &= median<=limits['light_ratio_max'] and p95<=limits['light_ratio_max']
        if spec['id'] in p0['performance']['slow_cases']: passed &= dist['candidate']['median_ms']<=base['warm']['median_ms']
        report['comparisons'].append({'case':spec['id'],**dist,'median_ratio':median,'p95_ratio':p95,'passed':bool(passed),
            'frozen_p95_ceiling_ms':base['frozen_p95_ceiling_ms'],'noise_retested':spec in noisy})
    targets=[s for s in specs if s['id'] in profile['performance']['target_cases']]
    def target_round(round_index,selected):
        for spec in selected:
            for version in (('baseline','candidate') if round_index%2==0 else ('candidate','baseline')):
                row=child(__file__,{'installation':ids[version]['path'],'spec':spec,'repeats':args.repeats,
                    'rail':str(paired_linear) if spec['id']=='adopted-earth' else None,'hermite':version=='candidate'},'--measure-target')
                row.pop('comparison_states',None)
                if row['status']!='ok': raise RuntimeError(row)
                if config := row.get('rail'):
                    config['interpolation']='CDE2TRK2/hermite-v1' if version=='candidate' else 'CDE2TRK1/linear-v1'
                report['targets'].append({'round':round_index,'version':version,**row});save()
                print(json.dumps({'phase':'target-same-knots','round':round_index,'version':version,'case':spec['id'],'warm':row['warm']}),flush=True)
    for round_index in range(2): target_round(round_index,targets)
    noisy_targets=[s for s in targets if any(r['spec']['id']==s['id'] and r['warm']['p95_ms']/r['warm']['median_ms']>1.25 for r in report['targets'])]
    if noisy_targets:
        for round_index in range(2,4): target_round(round_index,noisy_targets)
    for spec in targets:
        dist={v:stats([x['complete_ms'] for r in report['targets'] if r['spec']['id']==spec['id'] and r['version']==v for x in r['runs']]) for v in ids}
        median=dist['candidate']['median_ms']/dist['baseline']['median_ms'];p95=dist['candidate']['p95_ms']/dist['baseline']['p95_ms']
        base=next(r for r in frozen['cases'] if r['spec']['id']==spec['id'])
        report['target_comparisons'].append({'case':spec['id'],**dist,'median_ratio':median,'p95_ratio':p95,
            'passed':median<=.8 and p95<=1 and dist['candidate']['p95_ms']<=base['frozen_p95_ceiling_ms'],
            'frozen_p95_ceiling_ms':base['frozen_p95_ceiling_ms'],'noise_retested':spec in noisy_targets})
    scenarios=[('moving-moon',directory/'linear.trk',directory/'hermite.trk','same-knots'),
               ('moon-flyby',directory/'linear.trk',directory/'hermite.trk','same-knots'),
               ('adopted-earth',paired_linear,directory/'adopted-hermite-same-knots.trk','same-knots')]
    if args.accuracy_report:
        accuracy=json.loads(args.accuracy_report.read_text());report['accuracy_report_sha256']=p1.digest(args.accuracy_report)
        if accuracy.get('passed'):
            candidate=accuracy['candidate'];path=Path(candidate['path'])
            if p1.digest(path)!=candidate['sha256']: raise ValueError('Accuracy candidate changed')
            scenarios.append(('adopted-earth',paired_linear,path,'accuracy-qualified-different-interval'))
    def cached_round(round_index,selected):
        for case,old,new,comparison in selected:
            for version in (('baseline','candidate') if round_index%2==0 else ('candidate','baseline')):
                row=child(__file__,{'installation':ids[version]['path'],'case':case,
                    'rail':str(old if version=='baseline' else new),'repeats':args.repeats})
                report['cached'].append({'round':round_index,'version':version,'comparison':comparison,**row});save()
                print(json.dumps({'phase':'cached','round':round_index,'version':version,'case':case,'warm':row['warm']}),flush=True)
    for round_index in range(2): cached_round(round_index,scenarios)
    noisy_cached=[s for s in scenarios if any(r['case']==s[0] and r['comparison']==s[3] and
        r['warm']['p95_ms']/r['warm']['median_ms']>profile['performance']['noise_ratio'] for r in report['cached'])]
    for round_index in range(2,4): cached_round(round_index,noisy_cached)
    report['performance_passed']=all(row['passed'] for row in [*report['comparisons'],*report['target_comparisons']]);save()
    print(json.dumps({'performance_passed':report['performance_passed'],'compatibility_passed':report['compatibility_passed'],'sha256':p1.digest(args.output)}))


if __name__=='__main__':
    if sys.argv[1:]==['--measure']: measure(json.load(sys.stdin))
    elif sys.argv[1:]==['--measure-target']: measure_target(json.load(sys.stdin))
    else: main()
