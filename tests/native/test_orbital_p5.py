"""P5 independent workspaces, common transactions, and deterministic sampling."""
import copy
import math

import numpy as np
import pytest

from cde2.maneuvers.groups import POLICY, enable
from cde2.maneuvers.model import parse_plan
from cde2.maneuvers.native import NativeSampler
from cde2.maneuvers.preview import calculate, restore, snapshot_identity
from tests.unit.test_orbital_p5 import plan


def kepler(time, eccentricity, radius):
    a = radius/(1-eccentricity)
    rate = math.sqrt(6.6743e-11*5.972168e24/a**3)
    mean = rate*time
    anomaly = mean
    for _ in range(32):
        delta = (anomaly-eccentricity*math.sin(anomaly)-mean)/(1-eccentricity*math.cos(anomaly))
        anomaly -= delta
        if abs(delta) < 2e-16:
            break
    c, s = math.cos(anomaly), math.sin(anomaly)
    q = math.sqrt(1-eccentricity**2)
    speed = rate/(1-eccentricity*c)
    return (a*(c-eccentricity), a*q*s, 0), (-a*s*speed, a*q*c*speed, 0)


def scene(tmp_path, *, count=4, workers=1, policy=POLICY, hermite=False):
    from tools.benchmarks.maneuver_preview import scene as fixture
    import rebound
    from cde2.streams.rail_table import RailTable
    initial, snapshot_fn, original_table = fixture(tmp_path, 1)
    mu = 6.6743e-11*5.972168e24
    initial.sim.ri_ias15.adaptive_mode = rebound.Simulation().ri_ias15.adaptive_mode
    initial.sim.particles[0].vy = math.sqrt(mu*1.7/7e6)
    for index in range(1, count):
        radius = 7e6+index*1000
        initial.sim.add(m=0, x=radius, vy=math.sqrt(mu/radius))
        initial.register(f'ship_{index}', index)
    snapshot = snapshot_fn()
    snapshot['render_indices'].update(initial.body_indices)
    original_table.close()
    if hermite:
        import json
        import struct
        path = tmp_path/'hermite.trk'
        table = RailTable(snapshot['rail']['path'])
        header = {**table.header, 'schema': 'cde2.trajectory_rails.v2', 'version': 2,
                  'interpolation': 'hermite-v1', 't_start_seconds': 0., 't_end_seconds': 20000.,
                  'epoch': '2026-05-21 UTC', 'et_start_seconds_tdb': 832593669.1851524,
                  'observer': 'SSB', 'abcorr': 'NONE', 'source': {'test': 'stationary Earth'}}
        rows = table.sample(0)*2
        table.close()
        encoded = json.dumps(header).encode()
        path.write_bytes(b'CDE2TRK2'+struct.pack('<I', len(encoded))+encoded+np.asarray(rows,dtype='<f8').tobytes())
        snapshot['rail'] = {'path': str(path)}
    flight, table = restore(snapshot)
    enable(flight, policy, workers=workers)
    snapshot['rail']['descriptor'] = table.descriptor.to_dict()
    return flight, table, snapshot


@pytest.mark.parametrize('workers', [1, 2, 4])
def test_independent_steps_and_queries_match_analytic_reference(tmp_path, workers):
    flight, table, _ = scene(tmp_path, workers=workers)
    try:
        flight.native.diagnostics()
        flight.advance_to_boundary(3600)
        groups = flight.native.groups
        assert len(groups.sessions) == 4
        times = np.linspace(0, 3600, 257)
        sample = NativeSampler(flight, tuple(flight.body_indices))
        values = sample.sample_trajectory(times)
        before = [g.sim.__reduce__()[1][0] for g in groups.sessions]
        np.testing.assert_array_equal(sample.sample_trajectory(times[::-1]), values[::-1])
        assert before == [g.sim.__reduce__()[1][0] for g in groups.sessions]
        for index, body in enumerate(flight.body_indices):
            eccentricity = .7 if body == 'ship' else 0
            radius = 7e6+index*1000
            expected = np.asarray([kepler(float(t), eccentricity, radius) for t in times])
            assert np.linalg.norm(values[:, index, :3]-expected[:, 0], axis=1).max() < .01
            assert np.linalg.norm(values[:, index, 3:]-expected[:, 1], axis=1).max() < 1e-5
        hashes = [g.native.trajectory_info()['step_hash'] for g in groups.sessions]
        assert len(set(hashes)) > 1
        assert flight.native.trajectory_info()['cache_bytes'] <= 16*1024*1024
    finally:
        table.close()


def test_worker_count_preserves_bits_and_complete_group_restore(tmp_path):
    flight, table, source = scene(tmp_path)
    try:
        flight.advance_to_boundary(120)
        snapshot = {**source, **flight.snapshot()}
        first, reader1 = restore(snapshot)
        second, reader2 = restore(snapshot)
        try:
            second.native.groups.workers = 4
            for end in (300, 600, 3600):
                first.advance_to_boundary(end)
                second.advance_to_boundary(end)
                assert first.native.trajectory_info() == second.native.trajectory_info()
                for a, b in zip(first.native.groups.sessions, second.native.groups.sessions):
                    assert a.sim == b.sim
                ids = tuple(first.body_indices)
                query = [end, end-50, end-50]
                assert NativeSampler(first, ids).sample_trajectory(query).tobytes() == NativeSampler(second, ids).sample_trajectory(query).tobytes()
        finally:
            reader1.close(); reader2.close()
    finally:
        table.close()


@pytest.mark.parametrize('failed', [0, 1, 3])
@pytest.mark.parametrize('workers', [1, 4])
def test_any_group_failure_rolls_back_every_integrator_and_coverage(tmp_path, failed, workers):
    flight, table, _ = scene(tmp_path, workers=workers)
    try:
        flight.advance_to_boundary(100)
        groups = flight.native.groups.sessions
        groups[failed].sim.exit_max_distance = 1
        before = [g.sim.__reduce__()[1][0] for g in groups]
        parent = flight.sim.__reduce__()[1][0]
        state = copy.deepcopy(flight.status())
        info = flight.native.trajectory_info()
        sampler = NativeSampler(flight, tuple(flight.body_indices))
        old = sampler.sample_trajectory([50, 100]).tobytes()
        assert flight.native.advance_to_boundary(200) != 0
        assert [g.sim.__reduce__()[1][0] for g in groups] == before
        assert flight.sim.__reduce__()[1][0] == parent
        assert flight.status() == state
        assert flight.native.trajectory_info() == info
        assert sampler.sample_trajectory([50, 100]).tobytes() == old
        with pytest.raises(RuntimeError): sampler.sample_trajectory([200])
        groups[failed].sim.exit_max_distance = 0
        flight.advance_to_boundary(200)
        assert all(g.sim.t == 200 for g in groups)
    finally:
        table.close()


def test_graph_changes_preserve_fuel_history_and_unaffected_workspace(tmp_path):
    flight, table, source = scene(tmp_path)
    try:
        flight.advance_to_boundary(100)
        stable = flight.native.groups.sessions[-1]
        before = stable.sim.__reduce__()[1][0]
        flight.schedule(plan('ship', 'ship_1'), 110)
        flight._due()
        assert flight.native.groups.topology == (('ship', 'ship_1'), ('ship_2',), ('ship_3',))
        assert flight.native.groups.sessions[-1] is stable
        assert stable.sim.__reduce__()[1][0] == before
        raw = {**source, **flight.snapshot()}
        flight.advance(120)
        other, reader = restore(raw)
        try:
            other.advance(120)
            assert flight.status() == other.status()
            assert flight.nodes == other.nodes
            assert flight.events == other.events
            assert flight.crafts['ship'].fuel_mass_kg < 100
        finally: reader.close()
    finally: table.close()


def test_sampling_density_and_group_policy_are_separate_identities(tmp_path):
    flight, table, source = scene(tmp_path)
    try:
        snapshot = {**source, **flight.snapshot()}
        old = copy.deepcopy(snapshot)
        old['rail_grouping'] = 'single-v1'; old.pop('group_states')
        assert snapshot_identity(snapshot) != snapshot_identity(old)
        results = [calculate(snapshot, {'horizon_s': 3600, 'samples': n, '_diagnostics': True}) for n in (64, 1024)]
        assert results[0]['final_states'] == results[1]['final_states']
        assert results[0]['diagnostics']['trajectory'] == results[1]['diagnostics']['trajectory']
    finally: table.close()


def test_coupled_and_unknown_modes_never_silently_split(tmp_path):
    flight, table, _ = scene(tmp_path)
    try:
        flight.sim.G = 1
        with pytest.raises(Exception, match='independence'):
            flight.advance_to_boundary(1)
        flight.sim.G = 0
        with pytest.raises(ValueError): enable(flight, 'unknown')
        with pytest.raises(ValueError): enable(flight, POLICY, workers=5)
        with pytest.raises(ValueError): enable(flight, POLICY, workers=0)
    finally: table.close()


@pytest.mark.parametrize('kind', ['impulse', 'burn', 'curve', 'depletion', 'revision'])
@pytest.mark.parametrize('hermite', [False, True])
def test_grouped_events_fuel_revisions_and_preview_live(tmp_path, monkeypatch, kind, hermite):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))
    from orbital_p0 import make_plan
    flight, table, source = scene(tmp_path, hermite=hermite)
    try:
        raw = make_plan(kind)
        flight.schedule(parse_plan(raw), 0)
        if kind == 'revision':
            replacement = copy.deepcopy(raw)
            replacement['revision'] = 2
            replacement['segments'][0].update(start_s=0, duration_s=60,
                thrust_curve=[{'t_s': 0, 'thrust_n': 5}, {'t_s': 60, 'thrust_n': 5}])
            flight.schedule(parse_plan(replacement), 120, replace=True)
        snapshot = {**source, **flight.snapshot()}
        result = calculate(snapshot, {'horizon_s': 3600, 'samples': 256, 'required_body_ids': ['ship', 'earth']})
        flight.node_reference_ids = ['ship', 'earth']
        flight.advance(3600)
        for body, state in result['final_states'].items():
            actual = flight.state(body, 3600)
            assert math.dist(actual[0], state[0]) < .1
            assert math.dist(actual[1], state[1]) < 1e-4
        assert flight.status() == result['crafts']
        assert flight.nodes == result['nodes']
    finally: table.close()


def test_impulse_right_side_and_display_units_are_read_only(tmp_path):
    from tests.unit.test_native_maneuvers import definition
    flight, table, _ = scene(tmp_path)
    try:
        raw = definition(kind='impulse')
        raw['segments'][0]['start_s'] = 10
        flight.schedule(parse_plan(raw), 0)
        event = flight.advance_to_boundary(20)
        assert event['time_s'] == 10 and not event['continuous']
        before = [g.sim.__reduce__()[1][0] for g in flight.native.groups.sessions]
        sampler = NativeSampler(flight, ['ship'])
        sampler.meters = .01
        values = sampler.sample_trajectory([9, 10])
        np.testing.assert_array_equal(values[1, 0], np.concatenate(event['right']['ship'])*.01)
        assert before == [g.sim.__reduce__()[1][0] for g in flight.native.groups.sessions]
    finally: table.close()


def test_mid_burn_snapshot_restores_complete_workspace_without_mutation(tmp_path):
    from tests.unit.test_native_maneuvers import definition
    flight, table, source = scene(tmp_path)
    try:
        flight.schedule(parse_plan(definition(duration=600)), 0)
        flight.advance_to_boundary(100)
        before = [g.sim.__reduce__()[1][0] for g in flight.native.groups.sessions]
        snapshot = {**source, **flight.snapshot()}
        assert before == [g.sim.__reduce__()[1][0] for g in flight.native.groups.sessions]
        other, reader = restore(snapshot)
        try:
            second_snapshot = other.snapshot()
            assert [row['simulation'] for row in second_snapshot['group_states']] == [g.sim.__reduce__()[1][0] for g in other.native.groups.sessions]
            flight.advance_to_boundary(200)
            other.advance_to_boundary(200)
            assert flight.status() == other.status()
            for a, b in zip(flight.native.groups.sessions, other.native.groups.sessions):
                assert a.sim == b.sim
        finally: reader.close()
    finally: table.close()


def test_snapshot_rejects_wrong_epoch_missing_id_and_parent_mismatch(tmp_path):
    flight, table, source = scene(tmp_path)
    try:
        flight.advance_to_boundary(100)
        snapshot = {**source, **flight.snapshot()}
        bad = copy.deepcopy(snapshot); bad['group_states'].pop()
        with pytest.raises(ValueError): restore(bad)
        bad = copy.deepcopy(snapshot)
        bad['group_states'][0]['body_indices'] = {'ship': 9}
        with pytest.raises(ValueError): restore(bad)
        import rebound
        changed = rebound.Simulation(snapshot['simulation']); changed.t += 1
        bad = {**snapshot, 'simulation': changed.__reduce__()[1][0]}
        with pytest.raises(ValueError): restore(bad)
    finally: table.close()


def test_coverage_requires_every_group_and_resource_failure_is_atomic(tmp_path):
    flight, table, _ = scene(tmp_path)
    try:
        flight.advance_to_boundary(100)
        group = flight.native.groups.sessions[-1]
        # Explicitly invalidate just one group's sealed window via a new
        # standalone transaction. Even a Rail-only query must detect the gap.
        group.native.advance_to_boundary(101)
        with pytest.raises(RuntimeError): NativeSampler(flight, ['earth']).sample_trajectory([50])
        with pytest.raises(Exception, match='common accepted boundary'): flight.native.groups.prepare()
    finally: table.close()


def test_group_resource_exhaustion_never_commits_a_partial_epoch(tmp_path):
    flight, table, _ = scene(tmp_path)
    try:
        flight.advance_to_boundary(1)
        groups = flight.native.groups.sessions
        for group in groups:
            group.sim.ri_ias15.epsilon = 0
            group.sim.dt = .001
        before = [g.sim.__reduce__()[1][0] for g in groups]
        parent = flight.sim.__reduce__()[1][0]
        old = flight.native.trajectory_info()
        assert flight.native.advance_to_boundary(10) == 12
        assert [g.sim.__reduce__()[1][0] for g in groups] == before
        assert flight.sim.__reduce__()[1][0] == parent
        assert flight.native.trajectory_info() == old
    finally: table.close()


def test_regrouping_add_remove_preserves_stable_workspace_and_outer_ledger(tmp_path):
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.native import NativeContext
    flight, table, _ = scene(tmp_path)
    try:
        flight.advance_to_boundary(100)
        flight.crafts['ship_1'].fuel_mass_kg = 47
        flight.history.append({'accepted': 'history'})
        states = flight.native.groups.snapshot()
        parent = flight.sim.copy()
        parent.remove(index=0); parent.reset_integrator()
        parent.add(x=9e6, vy=6000)
        core = NativeContext(parent); core.configure_rail(*flight.native._rail_settings)
        mapping = {'ship_1': 0, 'ship_2': 1, 'ship_3': 2, 'new': 3}
        changed = FlightDynamics(parent, flight.units, mapping, native=core, external_state=core.external_state)
        changed.history = copy.deepcopy(flight.history)
        for body, index in mapping.items():
            changed.register(body, index, fuel=flight.crafts[body].fuel_mass_kg if body in flight.crafts else 100)
        enable(changed, POLICY)
        changed.native.groups.inherit(states)
        unchanged = next(g for g in changed.native.groups.sessions if g.ids == ('ship_1',))
        original = next(g for g in flight.native.groups.sessions if g.ids == ('ship_1',))
        assert unchanged.sim == original.sim
        assert changed.crafts['ship_1'].fuel_mass_kg == 47 and changed.history == flight.history
        assert 'ship' not in changed.body_indices
        changed.advance_to_boundary(200)
        assert changed.sim.t == 200
    finally: table.close()


def test_group_policy_switch_revokes_previous_confirmation_context(tmp_path):
    from cde2.maneuvers.service import ManeuverService
    flight, table, source = scene(tmp_path)
    service = ManeuverService(lambda: flight, end_time=3600, snapshot=lambda: {**source, **flight.snapshot()})
    try:
        service.snapshot()
        revision = service.context_revision
        enable(flight, 'single-v1')
        service.snapshot()
        assert service.context_revision == revision+1
        flight.advance(100)
        assert flight.sim.t == 100 and flight.native.groups is None
    finally:
        service.close(); table.close()


@pytest.mark.parametrize('hook', ['heartbeat', 'pre_timestep_modifications', 'post_timestep_modifications', 'additional_forces'])
def test_parent_callbacks_are_rejected_before_rebound_copy_can_drop_them(tmp_path, hook):
    from cde2.maneuvers.model import ManeuverError
    flight, table, _ = scene(tmp_path)
    called = []
    try:
        setattr(flight.sim, hook, lambda _: called.append(True))
        with pytest.raises((ManeuverError, RuntimeError)):
            flight.native.groups.prepare()
        assert not flight.native.groups.sessions and not called and flight.sim.t == 0
    finally: table.close()


def test_grouped_prediction_crash_leaves_live_state_and_future_work_usable(tmp_path):
    import time
    from cde2.maneuvers.preview import PredictionJob
    flight, table, source = scene(tmp_path)
    job = None
    try:
        snapshot = {**source, **flight.snapshot()}
        before = copy.deepcopy(flight.status())
        job = PredictionJob(snapshot, {'horizon_s': 3600, 'samples': 8192})
        job.process.terminate(); job.process.join(2)
        deadline = time.monotonic()+5
        result = None
        while result is None and time.monotonic() < deadline:
            result = job.poll()
            time.sleep(.01)
        assert result is not None and not result['ok']
        assert flight.status() == before and flight.sim.t == 0
        flight.advance_to_boundary(100)
        assert calculate({**source, **flight.snapshot()}, {'horizon_s': 100, 'samples': 64})['complete']
    finally:
        if job is not None: job.close()
        table.close()
