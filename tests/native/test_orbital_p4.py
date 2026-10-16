"""All Rail consumers share physical states before display scaling."""
import ctypes as ct
import json
import os
import subprocess

import numpy as np
import pytest
import rebound

from cde2.maneuvers.native import NativeContext
from cde2.streams.rail_table import RailTable
from tests.unit.test_orbital_p4 import fixture


@pytest.mark.parametrize('start,dt', [(0.,10.),(1e8,10.),(1e12,10.1)])
def test_python_flight_and_jolt_match_and_old_abi_rejects(tmp_path,start,dt):
    path=fixture(tmp_path/'rail.trk',start=start,dt=dt)
    table=RailTable(path)
    sim=rebound.Simulation(); sim.G=0
    core=NativeContext(sim)
    core.configure_rail(table,0,[],0)
    times=[start+t for t in (0.,17.,9.99999,10.,10.00001,1.25,16.,1.25)]
    times += [start+dt,np.nextafter(start+dt,start),np.nextafter(start+dt,start+17)]
    expected=np.asarray([table.sample(t) for t in times])
    try:
        native=np.asarray([list(core.rail_sample(t)) for t in times])[:,None,:]
        assert np.array_equal(native,expected)
        binary=os.environ['CDE2_JOLT_CONSUMER']
        result=subprocess.run([binary,'--rail-query',str(path),*map(str,times)],capture_output=True,text=True,check=True)
        jolt=np.asarray([json.loads(line) for line in result.stdout.splitlines()])
        assert np.array_equal(jolt,expected)
        assert core.lib.cde2_fc_rail(ct.byref(sim),table._file.fileno(),table.data_offset,
            table.frame_count,table.body_count,table.sample_dt,0,0,None,None,0) != 0
        previous=list(core.rail_sample(start+5))
        with pytest.raises(RuntimeError): core.rail_sample(start+18)
        assert list(core.rail_sample(start+5)) == previous
        core.diagnostics()
        for t in times: assert core.external_state('earth',t) == tuple(table.sample(t)[0])
        assert core.metrics()['rail_queries'] == 0
    finally: table.close()


@pytest.mark.parametrize('changes', [{'units':{'position':'pixels'}},{'body_count':True},
    {'frame_count':float('nan')},{'frame':''},{'observer':[]},{'source':None},
    {'interpolation':'future-v2'},{'duration_seconds':18},{'bodies':[{'body_id':''}]}])
def test_jolt_rejects_malformed_v2(tmp_path,changes):
    path=fixture(tmp_path/'bad.trk',changes=changes)
    result=subprocess.run([os.environ['CDE2_JOLT_CONSUMER'],'--rail-query',str(path),'0'],capture_output=True)
    assert result.returncode!=0


@pytest.mark.parametrize('bad_row', [None, 21844, 21845, 49999])
def test_jolt_validates_every_chunk_and_final_row_before_serving(tmp_path, bad_row):
    import struct
    source = fixture(tmp_path/'template.trk')
    table = RailTable(source)
    header = dict(table.header)
    table.close()
    header.update(frame_count=50000, sample_dt_seconds=1., duration_seconds=49999., t_end_seconds=49999.)
    states = np.zeros((50000, 6), dtype='<f8')
    if bad_row is not None:
        states[bad_row, 5] = np.nan
    encoded = json.dumps(header).encode()
    path = tmp_path/'chunked.trk'
    path.write_bytes(b'CDE2TRK2'+struct.pack('<I',len(encoded))+encoded+states.tobytes())
    result = subprocess.run([os.environ['CDE2_JOLT_CONSUMER'],'--rail-query',str(path),'0','49999'],
                            capture_output=True,text=True)
    if bad_row is None:
        assert result.returncode == 0, result.stderr
        assert np.array_equal(np.asarray([json.loads(line) for line in result.stdout.splitlines()]),
                              np.zeros((2, 1, 6)))
    else:
        assert result.returncode != 0 and 'Non-finite Rail state' in result.stderr


def rail_flight(tmp_path):
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    table=RailTable(fixture(tmp_path/'flight.trk'))
    sim=rebound.Simulation();sim.G=0;sim.integrator='ias15'
    sim.add(x=107000000,vy=7546)
    native=NativeContext(sim);native.configure_rail(table,6.6743e-11,[(0,5.972168e24)],0)
    flight=FlightDynamics(sim,Units(1),{'ship':0},native=native,external_state=native.external_state)
    flight.register('ship',0,850,100)
    def snapshot():
        return {**flight.snapshot(),'rail':{'path':str(table.path),'descriptor':table.descriptor.to_dict()}}
    return flight,table,snapshot


def test_hermite_failure_restores_pending_state_and_retains_published_fuel(tmp_path):
    from cde2.maneuvers.model import parse_plan
    from tests.unit.test_native_maneuvers import definition
    flight,table,snapshot=rail_flight(tmp_path)
    try:
        flight.schedule(parse_plan(definition(duration=10)),0)
        flight.advance(2)
        before=flight.sim.__reduce__()[1][0]
        fuel=flight.crafts['ship'].fuel_mass_kg
        history=list(flight.history);events=list(flight.events)
        assert fuel<100
        assert flight.native.advance_to_boundary(20)
        assert flight.sim.__reduce__()[1][0]==before
        assert flight.crafts['ship'].fuel_mass_kg==fuel
        assert flight.history==history and flight.events==events
    finally: table.close()


def test_hermite_display_sampling_and_prediction_crash_are_isolated(tmp_path):
    from cde2.maneuvers.model import parse_plan
    from cde2.maneuvers.preview import PredictionJob,calculate
    from tests.unit.test_native_maneuvers import definition
    flight,table,snapshot=rail_flight(tmp_path)
    job=None
    try:
        results=[calculate(snapshot(),{'horizon_s':16,'samples':n,'_diagnostics':True}) for n in (16,4096)]
        assert results[0]['final_states']==results[1]['final_states']
        flight.schedule(parse_plan(definition(duration=10)),0)
        job=PredictionJob(snapshot(),{'horizon_s':16,'samples':8192})
        job.process.terminate();job.process.join(2)
        assert not job.poll()['ok']
        flight.advance(5)
        assert flight.executions['ship'].status=='running' and flight.crafts['ship'].fuel_mass_kg<100
    finally:
        if job: job.close()
        table.close()


def test_rail_policy_or_time_context_revokes_existing_token(tmp_path):
    from cde2.maneuvers.service import ManeuverService
    from tests.unit.test_native_maneuvers import definition,wait_result
    flight,table,snapshot=rail_flight(tmp_path)
    current=snapshot()
    service=ManeuverService(lambda:flight,end_time=17,snapshot=lambda:current)
    try:
        request={'command':'maneuver.preview','request_id':'first','stream_instance_id':service.instance_id,
                 'body_id':'ship','plan':definition(),'effective_time_s':0,'horizon_s':16,'samples':16}
        assert service.handle(request,0)['queued']
        response=wait_result(service);assert response['ok'],response
        revision=service.context_revision
        # A new immutable physical context; startup normally creates a new
        # service. This guards reuse of the service by a future caller as well.
        current['rail']['descriptor']={**current['rail']['descriptor'],'epoch':'different epoch'}
        commit=service.handle({'command':'maneuver.commit','request_id':'commit','stream_instance_id':service.instance_id,
                              'body_id':'ship','preview_token':response['preview_token']},0)
        assert not commit['ok'] and commit['code']=='stale_preview'
        assert service.context_revision==revision+1 and not flight.executions
    finally: service.close(wait=True);table.close()
