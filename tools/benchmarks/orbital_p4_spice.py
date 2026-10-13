"""Independent, bounded CSPICE validation; generated data stays in managed temp.

Errors describe the explicitly recorded held-out times, not a continuous bound.
No reference CSPICE callback is used by production runtime code.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import struct
import sys
import time

import numpy as np
import orbital_p1 as p1

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(__file__).with_name('orbital_p4.json')


def summary(error):
    return {'max': float(np.max(error)), 'p95': float(np.quantile(error,.95))}


def vector_hermite(a,b,u,h):
    u=np.asarray(u)[:,None]; h=np.asarray(h)[:,None]
    d=b[:,:3]-a[:,:3]; c1=h*a[:,3:]
    c2=3*d-2*c1-h*b[:,3:]; c3=-2*d+c1+h*b[:,3:]
    result=np.column_stack((a[:,:3]+u*(c1+u*(c2+u*c3)), (c1+u*(2*c2+3*u*c3))/h))
    result[u[:,0]==0]=a[u[:,0]==0]; result[u[:,0]==1]=b[u[:,0]==1]
    return result


def queries(duration,dt,profile):
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(dt) or dt <= 0:
        raise ValueError('duration and interval must be finite and positive')
    n=math.ceil(duration/dt)
    # Every interval midpoint, plus reproducible asymmetric/knot-side samples.
    selected=np.unique(np.linspace(0,n-1,min(n,profile['stratified_intervals'])).astype(int))
    left=np.concatenate((np.arange(n),selected,selected,selected,selected))
    fractions=np.concatenate((np.full(n,.5),np.full(len(selected),profile['fractions'][0]),
        np.full(len(selected),profile['fractions'][2]),np.full(len(selected),profile['knot_side_fraction']),
        np.full(len(selected),1-profile['knot_side_fraction'])))
    t0=left*dt; h=np.minimum(dt,duration-t0)
    return t0,h,fractions,t0+h*fractions


class Reference:
    def __init__(self,spice,header):
        self.spice=spice; self.header=header
        self.et=float(header['et_start_seconds_tdb'])

    def km(self,body,times):
        states,_=self.spice.spkezr(body['spice_target'],self.et+np.asarray(times),
            self.header['frame'],self.header['abcorr'],self.header['observer'])
        return np.asarray(states)

    def body(self,body,times):
        return self.km(body,times)*1000  # SI reference, independent of Rail units.

    def all(self,t):
        return np.asarray([self.body(body,float(t)) for body in self.header['bodies']])


def validate_interval(reference,dt,profile,report):
    requested_duration=float(profile['spice']['duration_s'])
    duration=(reference.et+requested_duration)-reference.et
    t0,h,u,times=queries(duration,dt,profile['spice'])
    # Explicit shortened-final-interval and closed coverage edge probes.
    tail_start=max(0.,duration-dt)
    tail_interval=duration-tail_start
    requested_tail_end=tail_start+tail_interval*.37
    actual_tail_end=(reference.et+requested_tail_end)-reference.et
    tail_h=actual_tail_end-tail_start
    t0=np.concatenate((t0,[0.,tail_start,tail_start,tail_start]))
    if tail_h <= 0:
        raise ValueError('duration is too short to represent the CSPICE short interval')
    h=np.concatenate((h,[min(dt,duration),tail_interval,tail_h,tail_h]))
    u=np.concatenate((u,[0.,1.,.21132486540518713,1.]))
    times=np.concatenate((times,[0.,duration,tail_start+tail_h*.21132486540518713,actual_tail_end]))
    # Use the represented relative endpoints and query times, as all consumers
    # do. Do not substitute the nominal short duration or idealized fraction.
    h=(t0+h)-t0; u=(times-t0)/h
    row={'dt_s':dt,'query_count_per_body':len(times),'bodies':[], 'passed':True,
         'requested_duration_s':requested_duration,'actual_duration_s':duration,
         'short_final':{'start_s':float(t0[-1]),'end_s':float(times[-1]),'h_s':float(h[-1]),
                       'requested_end_s':requested_tail_end,
                       'cspice_elapsed_s':float((reference.et+times[-1])-(reference.et+t0[-1]))}}
    raw_directory=ROOT/'temp/reports'/report['raw_directory']/str(dt)
    raw_directory.mkdir(parents=True,exist_ok=True)
    np.savez_compressed(raw_directory/'times.npz',times_s=times,left_s=t0,h_s=h,u=u)
    mercury=next(b for b in reference.header['bodies'] if b['body_id']=='mercury')
    sun=next(b for b in reference.header['bodies'] if b['body_id']=='sun')
    days=np.unique(np.append(np.arange(0.,duration,86400.),duration))
    radius=np.linalg.norm(reference.body(mercury,days)[:,:3]-reference.body(sun,days)[:,:3],axis=1)
    perihelion=float(days[np.argmin(radius)])
    windows={'year':np.ones(len(times),bool), 'mercury-perihelion':abs(times-perihelion)<=86400,
             'fast-satellites':np.logical_or.reduce([abs(times-day*86400)<=86400 for day in (0,90,180,270)]),
             'first':times<=dt,'last':times>=duration-dt,'short-final':np.arange(len(times))>=len(times)-2}
    windows.update({f'fast-satellites-day-{day}':abs(times-day*86400)<=86400 for day in (0,90,180,270)})
    row['mercury_perihelion_daily_grid_s']=perihelion
    for body in reference.header['bodies']:
        errors={key:[] for key in ('hermite_p','hermite_v','linear_p','linear_v')}
        for begin in range(0,len(times),4096):
            part=slice(begin,begin+4096)
            a=reference.km(body,t0[part])*100000; b=reference.km(body,t0[part]+h[part])*100000
            truth=reference.body(body,times[part])
            # Match the generated cm Float64 knots before converting back to SI.
            candidate=vector_hermite(a,b,u[part],h[part])/100
            linear=(a+(b-a)*u[part,None])/100
            for name,value in (('hermite',candidate),('linear',linear)):
                errors[name+'_p'].extend(np.linalg.norm(value[:,:3]-truth[:,:3],axis=1))
                errors[name+'_v'].extend(np.linalg.norm(value[:,3:]-truth[:,3:],axis=1))
        errors={k:np.asarray(v) for k,v in errors.items()}
        raw_path=raw_directory/(body['body_id']+'.npz')
        np.savez_compressed(raw_path,**errors)
        budget=profile['budgets'].get(body['body_id'],profile['budgets']['other_each'])
        results=[]
        for name,mask in windows.items():
            if not np.any(mask):
                results.append({'window':name,'count':0,'status':'not_evaluated','passed':None})
                continue
            values={key:summary(error[mask]) for key,error in errors.items()}
            passed=(values['hermite_p']['max']<=budget['position_max_m'] and
                values['hermite_p']['p95']<=budget['position_p95_m'] and
                values['hermite_v']['max']<=budget['velocity_max_m_s'] and
                values['hermite_v']['p95']<=budget['velocity_p95_m_s'])
            row['passed'] &= passed
            results.append({'window':name,'count':int(mask.sum()),**values,
                            'status':'passed' if passed else 'failed','passed':bool(passed)})
        row['bodies'].append({'body_id':body['body_id'],'budget':budget,'windows':results,
                              'raw_path':str(raw_path),'raw_sha256':p1.digest(raw_path)})
        print(json.dumps({'dt_s':dt,'body':body['body_id'],'hermite_p':results[0]['hermite_p'],
                          'hermite_v':results[0]['hermite_v'],'passed':all(r['passed'] is not False for r in results)}),flush=True)
    report['intervals'].append(row)
    return row['passed']


def generate(reference,path,dt,duration,*,linear=False):
    from cde2.streams.rail_table import RailTable
    if not math.isfinite(dt) or dt <= 0 or not math.isfinite(duration) or duration <= 0:
        raise ValueError('Rail duration and interval must be finite and positive')
    header=copy.deepcopy(reference.header)
    header.update(schema='cde2.trajectory_rails.v1' if linear else 'cde2.trajectory_rails.v2',
        version=1 if linear else 2,interpolation='linear-v1' if linear else 'hermite-v1',
        t_start_seconds=0.,t_end_seconds=duration,duration_seconds=duration,
        sample_dt_seconds=dt,frame_count=math.ceil(duration/dt)+1)
    header['units']={'time':'s','position':'cm','velocity':'cm/s','mass':'kg','radius':'cm'}
    encoded=json.dumps(header,separators=(',',':')).encode()
    if path.exists():
        existing=RailTable(path,verify_all=True)
        try:
            if existing.header != header: raise ValueError('Existing candidate parameters differ')
        finally: existing.close()
        return path
    part=path.with_suffix('.part')
    path.parent.mkdir(parents=True,exist_ok=True)
    with part.open('xb') as out:
        out.write(b'CDE2TRK1' if linear else b'CDE2TRK2'); out.write(struct.pack('<I',len(encoded))); out.write(encoded)
        for start in range(0,header['frame_count'],4096):
            times=np.minimum(np.arange(start,min(start+4096,header['frame_count']))*dt,duration)
            states=np.stack([reference.km(b,times) for b in header['bodies']],axis=1)*100000
            out.write(states.astype('<f8').tobytes())
        out.flush(); os.fsync(out.fileno())
    table=RailTable(part,verify_all=True); table.close()
    os.replace(part,path)
    return path


def spacecraft_parameters(spec,profile):
    horizon=float(spec['horizon_s'])
    window=float(spec.get('advance_window_s',300.))
    samples=spec.get('samples',257)
    if not math.isfinite(horizon) or horizon <= 0 or not math.isfinite(window) or window <= 0:
        raise ValueError('spacecraft horizon and advance window must be finite and positive')
    if isinstance(samples,bool) or not isinstance(samples,int) or samples < 2:
        raise ValueError('spacecraft samples must be an integer of at least two')
    budget=dict(profile['budgets']['spacecraft'])
    budget.update(spec.get('budget',{}))
    for key in ('position_max_m','velocity_max_m_s'):
        if not math.isfinite(budget[key]) or budget[key] < 0:
            raise ValueError('spacecraft budgets must be finite and nonnegative')
    for key,value in budget.items():
        if key.startswith(('position_','velocity_')) and (not math.isfinite(value) or value < 0):
            raise ValueError('spacecraft budgets must be finite and nonnegative')
    grid=np.linspace(0.,horizon,samples)
    ends=np.append(np.arange(window,horizon,window),horizon)
    return horizon,grid,ends,budget


def spacecraft_budget_passed(position,velocity,budget):
    for quantity,errors,unit in (('position',position,'m'),('velocity',velocity,'m_s')):
        for quantile in ('max','p95'):
            key=f'{quantity}_{quantile}_{unit}'
            if not math.isfinite(errors[quantile]) or errors[quantile] < 0:
                return False
            if key in budget and errors[quantile] > budget[key]:
                return False
    return True


def spacecraft(reference,dt,directory,profile,raw_directory):
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.native import NativeContext,NativeSampler
    from cde2.streams.rail_table import RailTable
    parameters=[spacecraft_parameters(spec,profile) for spec in profile['spacecraft']]
    if not parameters:
        raise ValueError('spacecraft validation requires at least one case')
    # Give IAS15 trial force evaluations room past the last requested endpoint.
    coverage=max(p[0] for p in parameters)+max(3600.,2*dt)
    path=generate(reference,directory/f'flight-v2-{dt}-{coverage:.17g}.trk',dt,coverage)
    table=RailTable(path)
    results=[]
    try:
        states=reference.all(0); bodies=reference.header['bodies']
        masses=np.asarray([b['mass_kg'] for b in bodies])
        for spec,(horizon,grid,ends,budget) in zip(profile['spacecraft'],parameters):
            center=next(i for i,b in enumerate(bodies) if b['body_id']==spec['center'])
            radius=spec.get('periapsis_m',float(bodies[center]['radius'])/100+spec.get('altitude_m',0))
            mu=6.67430e-11*masses[center]
            speed=math.sqrt(mu*(1+spec['eccentricity'])/radius) if 'eccentricity' in spec else math.sqrt(2*mu/radius+spec['v_infinity_m_s']**2)
            initial=states[center].copy(); initial[0]+=radius; initial[4]+=speed
            oracle=rebound.Simulation(); oracle.G=0; oracle.gravity='none'; oracle.integrator='ias15'; oracle.rand_seed=17
            oracle.add(x=initial[0],y=initial[1],z=initial[2],vx=initial[3],vy=initial[4],vz=initial[5])
            def forces(ptr):
                sim=ptr.contents; p=sim.particles[0]
                positions=reference.all(sim.t)[:,:3]
                delta=positions-np.asarray([p.x,p.y,p.z])
                r2=np.sum(delta*delta,axis=1)
                accel=np.sum(delta*(6.67430e-11*masses/r2**1.5)[:,None],axis=0)
                p.ax,p.ay,p.az=accel
            oracle.additional_forces=forces
            sim=rebound.Simulation(); sim.G=0; sim.integrator='ias15'; sim.rand_seed=17
            values=initial*100
            sim.add(x=values[0],y=values[1],z=values[2],vx=values[3],vy=values[4],vz=values[5])
            native=NativeContext(sim); native.configure_rail(table,6.67430e-5,list(enumerate(masses)),0)
            flight=FlightDynamics(sim,Units(.01),{'ship':0},native=native,external_state=native.external_state)
            sampler=NativeSampler(flight,['ship'])
            expected=[]; measured=[]
            for t in grid:
                oracle.integrate(float(t))
                p=oracle.particles[0]; expected.append([p.x,p.y,p.z,p.vx,p.vy,p.vz])
            # Candidate uses P3 windows; only queries the accepted trajectory.
            measured.append(initial.tolist())
            for end in ends:
                old=float(sim.t)
                while float(sim.t)<end:
                    flight.advance_to_boundary(float(end))
                    if float(sim.t) <= old or float(sim.t) > end:
                        raise AssertionError('spacecraft failed to advance within the requested boundary')
                    times=grid[(grid>old)&(grid<=float(sim.t))]
                    if len(times): measured.extend(sampler.sample_trajectory(times)[:,0,:].tolist())
                    old=float(sim.t)
            measured=np.asarray(measured);expected=np.asarray(expected)
            if measured.shape != expected.shape or float(sim.t) != horizon:
                raise AssertionError('spacecraft actual coverage differs from requested samples/horizon')
            delta=measured-expected
            raw_directory.mkdir(parents=True,exist_ok=True)
            raw_path=raw_directory/(spec['id']+'.npz')
            np.savez_compressed(raw_path,times_s=grid,reference_si=expected,candidate_si=measured)
            p=summary(np.linalg.norm(delta[:,:3],axis=1)); v=summary(np.linalg.norm(delta[:,3:],axis=1))
            passed=spacecraft_budget_passed(p,v,budget)
            results.append({'case':spec['id'],'position_m':p,'velocity_m_s':v,'passed':passed,
                            'accuracy':{'status':'passed' if passed else 'failed',
                                'oracle':'IAS15 with independent direct CSPICE forces; not an independent integrator',
                                'budget':budget},
                            'requested':{'horizon_s':horizon,'samples':len(grid),'advance_window_s':spec.get('advance_window_s',300.)},
                            'actual':{'horizon_s':float(sim.t),'samples':len(measured),
                                'rail_coverage_s':table.header['duration_seconds'],'checked_spacecraft':1},
                            'raw_path':str(raw_path),'raw_sha256':p1.digest(raw_path)})
            print(json.dumps(results[-1]),flush=True)
        return results
    finally: table.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installation',type=Path,required=True)
    parser.add_argument('--rail',type=Path,required=True)
    parser.add_argument('--ephemeris-root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--profile',type=Path,default=PROFILE,help='Versioned profile; reported by content digest')
    parser.add_argument('--interval',type=int,action='append',help='Diagnostic subset; cannot claim full ladder acceptance')
    args=parser.parse_args()
    if args.output.exists() or not args.output.resolve().is_relative_to(ROOT/'temp/reports'):
        parser.error('Use a new managed temp/reports report')
    installation=p1.verify_installation(args.installation)
    sys.path.insert(0,str(args.installation/'python'))
    os.environ['CDE2_FLIGHT_CORE']=str(args.installation/'python/cde2/maneuvers/libcde2_flight_core.so')
    os.environ['CDE2_FLIGHT_BACKEND']='native'
    import spiceypy as spice
    from cde2.streams.rail_table import RailTable
    table=RailTable(args.rail); header=table.header; descriptor=table.descriptor.to_dict(); table.close()
    profile=json.loads(args.profile.read_text())
    if header['body_count']!=28 or header['epoch']!=profile['spice']['epoch']:
        raise ValueError('Rail differs from frozen real workload')
    manifest_path=args.ephemeris_root/'kernels.manifest.json'
    catalog=json.loads(manifest_path.read_text())['kernels']
    names=[Path(header['source']['tls']).name,*[Path(p).name for p in header['source']['bsp_load_order']]]
    declared={Path(row['path']).name:row for row in
              [header['source']['input_files']['tls'],*header['source']['input_files']['bsp']]}
    provenance=[]
    for name in names:
        entry=next(e for e in catalog if e['filename']==name)
        path=args.ephemeris_root/'kernels'/name
        if path.stat().st_size!=entry['bytes'] or p1.digest(path)!=entry['sha256']:
            raise ValueError('Unverified kernel '+name)
        if declared[name]['sha256']!=entry['sha256'] or declared[name]['bytes']!=entry['bytes']:
            raise ValueError('Adopted Rail kernel identity differs from manifest: '+name)
        objects=[]
        if entry['kind']=='SPK':
            objects=list(map(int,spice.spkobj(str(path))))
            if not objects: raise ValueError('Empty SPK '+name)
        elif entry['kind']=='LSK':
            text=path.read_text()
            if 'KPL/LSK' not in text or 'DELTET' not in text: raise ValueError('Invalid LSK '+name)
        spice.furnsh(str(path)); provenance.append({**entry,'spk_objects':objects})
    report={'schema':'cde2.orbital-p4-spice.v2','profile_sha256':p1.digest(args.profile),'profile':profile,
        'installation':installation,'adopted_rail':descriptor,'kernels':provenance,
        'kernel_manifest_sha256':p1.digest(manifest_path),'spice_version':spice.tkvrsn('TOOLKIT'),
        'machine':platform.platform(),'subset':bool(args.interval),'intervals':[],'selected_interval_s':None}
    report['raw_directory']=args.output.stem+'-raw'
    report['script_sha256']=p1.digest(__file__)
    report['source_manifest_sha256']=p1.digest(ROOT.parent/'source-manifest.json')
    report['loaded_kernel_order']=[spice.kdata(i,'ALL')[0] for i in range(spice.ktotal('ALL'))]
    report['time_semantics']='Knots describe the actual representable CSPICE ET offsets. Short-final requested and actual ends are both recorded. Held-out queries use direct Float64 epoch + relative time, with no state correction.'
    reference=Reference(spice,header)
    directory=ROOT/'temp/ephemeris/tests/orbital-p4'
    args.output.parent.mkdir(parents=True,exist_ok=True)
    def save(): args.output.write_text(json.dumps(report,indent=2)+'\n')
    save()
    try:
        for dt in (args.interval or profile['spice']['intervals_s']):
            before=time.perf_counter()
            passed=validate_interval(reference,dt,profile,report)
            report['intervals'][-1]['elapsed_s']=time.perf_counter()-before
            save()
            if passed:
                flights=spacecraft(reference,dt,directory,profile,
                    ROOT/'temp/reports'/report['raw_directory']/str(dt)/'spacecraft')
                report['intervals'][-1]['spacecraft']=flights; save()
                if all(row['passed'] for row in flights):
                    path=generate(reference,directory/f'year-hermite-{dt}.trk',dt,profile['spice']['duration_s'])
                    report['selected_interval_s']=dt
                    report['candidate']={'path':str(path),'sha256':p1.digest(path),'bytes':path.stat().st_size}
                    save(); break
        report['passed']=report['selected_interval_s'] is not None and not args.interval
        save(); print(json.dumps({'passed':report['passed'],'sha256':p1.digest(args.output)}))
    except BaseException as exc:
        report['exception']=f'{type(exc).__name__}: {exc}';save();raise
    finally: spice.kclear()


if __name__=='__main__': main()
