"""P4 policy, content identity, and recoverable adoption contracts."""
import asyncio
import dataclasses
import json
import math
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import struct
import threading
import shutil
from types import SimpleNamespace

import numpy as np
import pytest

from cde2.streams.rail_table import RailTable
from cde2.streams.rails import apply_add_body_command
from cde2.maneuvers.preview import FrozenSnapshot, PredictionCache
from cde2.operator.rail_adoption import RailAdoption


def test_parallel_selected_queries_preserve_order_and_own_their_results(tmp_path):
    count = 80
    header = json.dumps({"frame_count": 24, "body_count": count, "sample_dt_seconds": 1,
                         "bodies": [{"body_id": str(i)} for i in range(count)]}).encode()
    grid = np.arange(24*count*6, dtype="<f8").reshape(24, count, 6)
    path = tmp_path / "fleet.trk"
    path.write_bytes(b"CDE2TRK1" + struct.pack("<I", len(header)) + header + grid.tobytes())
    table = RailTable(path)
    def check(i):
        indices = [78, 1, 78] if i % 2 else [79, 0, 65, 2, 41, 79]
        step = (i*7) % 23
        expected = grid[step, indices] + .25*(grid[step+1, indices] - grid[step, indices])
        np.testing.assert_array_equal(table.sample_selected(step+.25, indices), expected)
    try:
        table.sample_array(0)[0] = -1
        np.testing.assert_array_equal(table.sample_array(0), grid[0])
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(check, range(120)))
    finally:
        table.close()


def fixture(path, *, start=0., dt=10., scale=1., changes=None, nonfinite=False, legacy=False):
    times = [(start+t)-start for t in (0.,dt,17.)]
    header = {'schema': 'cde2.trajectory_rails.v2', 'version': 2, 'interpolation': 'hermite-v1',
              'frame_count': 3, 'body_count': 1, 'sample_dt_seconds': dt,
              't_start_seconds': start, 't_end_seconds': start+17., 'duration_seconds': 17.,
              'units': {'time':'s','position':'m','velocity':'m/s','mass':'kg'},
              'epoch':'2026-05-21 UTC','et_start_seconds_tdb': 832593669.1851524,
              'frame':'ECLIPJ2000','observer':'SSB','abcorr':'NONE','source': {'test': 'cubic'},
              'bodies':[{'body_id':'earth','mass_kg':5.972168e24,'radius':6371000}]}
    if legacy:
        header.update(schema='cde2.trajectory_rails.v1', version=1, interpolation='linear_or_hermite_runtime')
    header.update(changes or {})
    states = [(scale*(1e8+t**3-2*t),0,0,scale*(3*t*t-2),0,0) for t in times]
    if nonfinite:
        states[1] = (math.nan,)*6
    encoded = json.dumps(header).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((b'CDE2TRK1' if legacy else b'CDE2TRK2')+struct.pack('<I',len(encoded))+encoded+
                     b''.join(struct.pack('<6d',*row) for row in states))
    return path


def test_relative_spawn_accepts_live_array_frame(tmp_path):
    table = RailTable(fixture(tmp_path / 'earth.trk'))
    try:
        rows = table.sample_array(1.)
        bodies = []
        command = {"type": "command", "command": "add_body", "body_id": "ship", "frame_mode": "relative",
                   "frame_body_id": "earth", "x": 10., "vy": 4.}
        args = SimpleNamespace(position_scale=2., radius_scale=1., default_radius=1.)
        assert apply_add_body_command(table, args, command, 1., rows, bodies)
        np.testing.assert_array_equal(bodies[0]["state"], rows[0] + [5., 0., 0., 0., 2., 0.])
    finally:
        table.close()


@pytest.mark.parametrize('start', [0., 1e8])
def test_cubic_nonmonotonic_short_final_and_derivative(tmp_path, start):
    table = RailTable(fixture(tmp_path/'with spaces 星历.trk', start=start))
    try:
        for t in [17.,10.,0.,1.25,16.,10.-1e-5,10.+1e-5,1.25]:
            row = table.sample(start+t)[0]
            actual = (start+t)-start
            assert row[0] == pytest.approx(1e8+actual**3-2*actual,abs=2e-8)
            assert row[3] == pytest.approx(3*actual**2-2,abs=2e-10)
        for t in [-1e-8,18.,math.nan,math.inf]:
            with pytest.raises(ValueError): table.sample(start+t)
        copy = table.sample(start)
        copy.clear()
        assert len(table.sample(start)) == 1
    finally:
        table.close()


@pytest.mark.parametrize('changes', [
    {'interpolation':'future-v2'}, {'version':3}, {'sample_dt_seconds':0},
    {'t_end_seconds':10}, {'t_end_seconds':21}, {'frame_count':1},
    {'units':{'position':'pixels'}}, {'frame':''}, {'et_start_seconds_tdb':float('nan')},
    {'bodies':[]}, {'body_count':True},
    {'sample_dt_seconds':True}, {'t_start_seconds':'0'}, {'et_start_seconds_tdb':None},
    {'bodies':[{'body_id':'earth','mass_kg':'100'}]},
])
def test_reject_malformed_new_contract(tmp_path, changes):
    with pytest.raises((ValueError, KeyError)):
        RailTable(fixture(tmp_path/'bad.trk',changes=changes))


def test_nonfinite_and_old_policy(tmp_path):
    with pytest.raises(ValueError,match='Non-finite'): RailTable(fixture(tmp_path/'nan.trk',nonfinite=True))
    table = RailTable(fixture(tmp_path/'old.trk',legacy=True))
    try:
        assert table.sample(-1) == table.sample(0)
        assert table.sample(100) == table.sample(20)
    finally: table.close()
    with pytest.raises(ValueError,match='policy'):
        RailTable(fixture(tmp_path/'unknown.trk',legacy=True,changes={'interpolation':'hermite-v1'}))


def test_snapshot_seals_content_and_rejects_replaced_path(tmp_path):
    path = fixture(tmp_path/'input.trk')
    snapshot = {'rail': {'path':str(path)}}
    frozen = FrozenSnapshot.seal(snapshot)
    assert 'descriptor' not in snapshot['rail']
    cache = PredictionCache()
    first = cache.rail(frozen.restore())
    original_stat = path.stat()
    changed = fixture(tmp_path/'new.trk',changes={'observer':'SUN'})
    os.replace(changed,path)
    os.utime(path,ns=(original_stat.st_atime_ns,original_stat.st_mtime_ns))
    try:
        assert FrozenSnapshot.seal(snapshot).identity != frozen.identity
        with pytest.raises(ValueError,match='identity'): cache.rail(frozen.restore())
    finally: cache.close()


@pytest.mark.parametrize('phase', ['prepared','promoted','config-written','committed'])
def test_recover_adoption_at_each_crash_boundary(tmp_path, phase):
    config = tmp_path/'operator'/'config.json'
    config.parent.mkdir(); config.write_bytes(b'old config')
    durable = tmp_path/'data'/'rails'/'rail.trk'
    durable.parent.mkdir(parents=True); durable.write_bytes(b'old rail')
    source = fixture(tmp_path/'candidate.trk')
    transaction = RailAdoption(config,durable)
    transaction.prepare(source)
    if phase != 'prepared': transaction.promote()
    if phase in ('config-written','committed'): config.write_bytes(b'new config')
    if phase == 'committed': transaction.finish()
    RailAdoption(config,durable).recover()
    RailAdoption(config,durable).recover()
    assert durable.read_bytes() == (source.read_bytes() if phase=='committed' else b'old rail')
    assert config.read_bytes() == (b'new config' if phase=='committed' else b'old config')
    assert not transaction.journal.exists()


def test_operator_config_failure_rolls_back_file_and_revision(tmp_path, monkeypatch):
    from cde2.operator.controller import OperatorController, OperatorError
    from tests._support import REPO_ROOT
    monkeypatch.setenv('CDE2_DATA_ROOT',str(tmp_path/'data'))
    monkeypatch.setenv('CDE2_TEMP_ROOT',str(tmp_path/'temp'))
    controller = OperatorController(REPO_ROOT,config_path=tmp_path/'operator'/'config.json')
    source = fixture(tmp_path/'temp'/'ephemeris'/'rails'/'solar_system_de440.trk')
    durable = tmp_path/'data'/'rails'/'solar_system_de440.trk'
    durable.parent.mkdir(parents=True); durable.write_bytes(b'old')
    def fail(*args): raise OSError('injected config failure')
    monkeypatch.setattr(controller.store,'save',fail)
    with pytest.raises(OperatorError,match='injected'):
        asyncio.run(controller._use_ephemeris_output(rails=True))
    assert controller.revision == 0 and durable.read_bytes() == b'old'
    assert not controller.store.path.exists()


def operator_candidate(tmp_path, monkeypatch):
    from cde2.operator.controller import OperatorController
    from tests._support import REPO_ROOT
    monkeypatch.setenv('CDE2_DATA_ROOT',str(tmp_path/'data'))
    monkeypatch.setenv('CDE2_TEMP_ROOT',str(tmp_path/'temp'))
    controller=OperatorController(REPO_ROOT,config_path=tmp_path/'operator'/'config.json')
    source=fixture(tmp_path/'temp/ephemeris/rails/solar_system_de440.trk')
    destination=tmp_path/'data/rails/solar_system_de440.trk'
    destination.parent.mkdir(parents=True);destination.write_bytes(b'previous rail')
    controller.store.save(controller.config,controller.revision)
    return controller, source, destination


@pytest.mark.parametrize('stage', ['prepare','promote','save'])
def test_adoption_failure_after_mutation_restores_both_files(tmp_path,monkeypatch,stage):
    from cde2.operator.controller import OperatorError
    controller,source,destination=operator_candidate(tmp_path,monkeypatch)
    before=controller.store.path.read_bytes()
    owner=controller.store if stage=='save' else controller._rail_adoption
    original=getattr(owner,stage)
    def fail(*args):
        original(*args)
        raise OSError('injected after '+stage)
    monkeypatch.setattr(owner,stage,fail)
    with pytest.raises(OperatorError,match='injected'):
        asyncio.run(controller._use_ephemeris_output(rails=True))
    assert destination.read_bytes()==b'previous rail'
    assert controller.store.path.read_bytes()==before and controller.revision==0
    assert not controller._rail_adoption.journal.exists()


def test_cancel_during_config_save_waits_for_complete_rollback(tmp_path,monkeypatch):
    controller,source,destination=operator_candidate(tmp_path,monkeypatch)
    before=controller.store.path.read_bytes()
    entered,release=threading.Event(),threading.Event()
    original=controller.store.save
    def slow(*args):
        result=original(*args);entered.set()
        assert release.wait(10)
        return result
    monkeypatch.setattr(controller.store,'save',slow)
    async def scenario():
        task=asyncio.create_task(controller._use_ephemeris_output(rails=True))
        try:
            while not entered.is_set(): await asyncio.sleep(.01)
            task.cancel();await asyncio.sleep(.01);task.cancel()
            assert controller._config_lock.locked() and not task.done()
        finally: release.set()
        with pytest.raises(asyncio.CancelledError): await task
        assert not controller._config_lock.locked()
    asyncio.run(scenario())
    assert destination.read_bytes()==b'previous rail'
    assert controller.store.path.read_bytes()==before and controller.revision==0


def test_adoption_uses_header_and_rejects_running_target(tmp_path,monkeypatch):
    from cde2.operator.controller import OperatorError
    controller,source,destination=operator_candidate(tmp_path,monkeypatch)
    active=dataclasses.replace(controller.config,
        streamer=dataclasses.replace(controller.config.streamer,source='rails'))
    monkeypatch.setattr(controller.supervisor,'record',lambda slot: SimpleNamespace(state='running',active_config=active) if slot=='streamer' else None)
    with pytest.raises(OperatorError,match='Stop Rail'):
        asyncio.run(controller._use_ephemeris_output(rails=True))
    assert destination.read_bytes()==b'previous rail'
    monkeypatch.setattr(controller.supervisor,'record',lambda slot: None)
    controller.config=dataclasses.replace(controller.config,ephemeris=dataclasses.replace(controller.config.ephemeris,
        duration_days=999,sample_dt_hours=12,rails_units='km'))
    asyncio.run(controller._use_ephemeris_output(rails=True))
    assert destination.read_bytes()==source.read_bytes()
    assert controller.config.streamer.t_end==17 and controller.config.runtime.time_scale==10
    assert controller.config.jolt.duration==17 and controller.config.jolt.position_scale==1e-9
    assert controller.revision==1


def test_explicit_operator_policy_and_legacy_default():
    from cde2.operator.models import default_config,parse_config
    from cde2.operator.commands import CommandFactory
    from tests._support import REPO_ROOT
    original=default_config(REPO_ROOT).to_dict()
    original['ephemeris'].pop('railInterpolation')
    config,issues=parse_config(original,REPO_ROOT)
    assert not issues and config.ephemeris.rail_interpolation=='linear-v1'
    original['ephemeris']['railInterpolation']='hermite-v1'
    config,issues=parse_config(original,REPO_ROOT)
    assert not issues
    command=CommandFactory(REPO_ROOT).ephemeris(config)
    index=command.argv.index('--rail-interpolation')
    assert command.argv[index+1]=='hermite-v1'


def test_interrupted_rollback_cleanup_remains_recoverable(tmp_path,monkeypatch):
    config=tmp_path/'config.json';config.write_bytes(b'old')
    destination=tmp_path/'rail.trk';destination.write_bytes(b'old rail')
    transaction=RailAdoption(config,destination)
    source=fixture(tmp_path/'candidate.trk')
    transaction.prepare(source);transaction.promote();config.write_bytes(b'new')
    original=Path.unlink
    def interrupt(path,*args,**kwargs):
        result=original(path,*args,**kwargs)
        if path.suffix=='.backup': raise OSError('interrupted cleanup')
        return result
    with monkeypatch.context() as m:
        m.setattr(Path,'unlink',interrupt)
        with pytest.raises(OSError): transaction.recover()
    transaction.recover()
    assert config.read_bytes()==b'old' and destination.read_bytes()==b'old rail'
    assert not transaction.journal.exists()


def test_generator_records_actual_cspice_short_final_time(tmp_path,monkeypatch):
    from tools.ephemeris import create_solar_system_from_spice as converter
    monkeypatch.setattr(converter,'source_metadata',lambda args:{'test':'representable ET'})
    epoch=832593669.1851524
    requested=120+44.4
    args=SimpleNamespace(duration_days=requested/86400,sample_dt_hours=120/3600,rail_interpolation='hermite-v1',
        rails_units='m',frame='ECLIPJ2000',observer='SSB',abcorr='NONE',epoch='2026-05-21 UTC',progress=0)
    body=converter.BodyDef('earth','Earth','399',5.972168e24,6371,'planet',{})
    class Spice:
        def spkezr(self,target,et,*args):
            # Exact constant velocity; inconsistent endpoint timing would
            # manufacture a nonzero velocity interpolation error.
            import numpy as np
            return np.column_stack((30*(et-epoch), 0*et, 0*et, 0*et+30, 0*et, 0*et)), 0
    path=tmp_path/'hermite.trk'
    converter.write_rails(path,args,Spice(),[body],epoch)
    table=RailTable(path)
    try:
        assert table.end==(epoch+requested)-epoch
        assert table.header['requested_duration_seconds']==requested
        assert table.end!=requested
        state=table.sample(120+(table.end-120)*.21132486540518713)[0]
        assert state[3]==pytest.approx(30000,abs=5e-8)
    finally: table.close()
    del args.rail_interpolation
    converter.write_rails(tmp_path/'default.trk',args,Spice(),[body],epoch)
    assert (tmp_path/'default.trk').read_bytes()[:8]==b'CDE2TRK1'


def test_access_path_is_not_physical_identity(tmp_path):
    first=fixture(tmp_path/'first.trk');second=tmp_path/'copied 星历.trk'
    shutil.copyfile(first,second)
    a=FrozenSnapshot.seal({'rail':{'path':str(first)}})
    b=FrozenSnapshot.seal({'rail':{'path':str(second)}})
    assert a.identity==b.identity and a.payload!=b.payload
    assert a.restore()['rail']['path']==str(first) and b.restore()['rail']['path']==str(second)


@pytest.mark.parametrize('stage', ['validation','copy','replace'])
def test_failure_before_rail_replacement_leaves_original_data(tmp_path,monkeypatch,stage):
    from cde2.operator.controller import OperatorError
    controller,source,destination=operator_candidate(tmp_path,monkeypatch)
    before=controller.store.path.read_bytes()
    if stage=='validation': fixture(source,nonfinite=True)
    elif stage=='copy':
        def fail(*args): raise OSError('injected copy failure')
        monkeypatch.setattr(shutil,'copyfileobj',fail)
    else:
        original=os.replace
        def fail(src,dst):
            if str(src).endswith('.stage'): raise OSError('injected replacement failure')
            return original(src,dst)
        monkeypatch.setattr(os,'replace',fail)
    with pytest.raises(OperatorError): asyncio.run(controller._use_ephemeris_output(rails=True))
    assert destination.read_bytes()==b'previous rail'
    assert controller.store.path.read_bytes()==before
    assert not controller._rail_adoption.journal.exists()
