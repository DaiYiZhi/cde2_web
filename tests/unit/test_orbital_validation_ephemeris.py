"""The ephemeris validator must exercise adopted interpolation and provenance."""
import hashlib
import importlib
import json
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace

import pytest


@pytest.fixture
def benchmark(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))
    return importlib.import_module('orbital_validation_ephemeris')


def test_missing_or_ambiguous_rail_is_not_precision_acceptance(tmp_path, benchmark):
    spec = {'id': 'missing', 'kind': 'ephemeris', 'data_root': str(tmp_path/'data')}
    result = benchmark.run_case(spec, tmp_path/'report', time.monotonic()+5)
    assert result['checks']['accuracy']['status'] == 'not_evaluated'
    assert result['checks']['correctness']['status'] == 'inconclusive'
    rails = tmp_path/'data/rails'
    rails.mkdir(parents=True)
    (rails/'a.trk').write_bytes(b'a'); (rails/'b.trk').write_bytes(b'b')
    with pytest.raises(benchmark.ReferenceUnavailable, match='found 2'):
        benchmark.select_rail(spec)
    config = tmp_path/'active.json'
    config.write_text(json.dumps({'schemaVersion': 4, 'config': {'streamer': {'source': 'rails', 'railsPath': 'data/rails/b.trk'}}}))
    selected, _ = benchmark.select_rail({**spec, 'operator_config_path': str(config)})
    assert selected == rails/'b.trk'


def test_held_out_grid_covers_requested_edges_without_clipping(benchmark):
    table = SimpleNamespace(start=0., end=365*86400., sample_dt=3600., frame_count=8761)
    values, requested = benchmark.held_out_times(table, {'max_probes': 4096})
    assert len(values) <= 4096 and values[0] == 0 and values[-1] == table.end
    assert any(value % 3600 != 0 for value in values)
    assert any(0 < value < 1e-300 for value in values)
    assert requested['duration_s'] == table.end
    with pytest.raises(ValueError, match='not silently clipped'):
        benchmark.held_out_times(table, {'duration_s': table.end+1})


def test_units_and_requested_frame_mismatch_are_rejected(benchmark):
    header = {'units': {'position': 'cm', 'velocity': 'cm/s', 'time': 's'}, 'frame': 'ECLIPJ2000',
              'observer': 'SSB', 'abcorr': 'NONE', 'epoch': 'test', 'et_start_seconds_tdb': 0.,
              'bodies': [{'body_id': 'earth', 'spice_target': '399'}]}
    assert benchmark.validate_metadata(header, {}) == .01
    with pytest.raises(ValueError, match='frame differs'):
        benchmark.validate_metadata(header, {'frame': 'J2000'})
    header['units']['velocity'] = 'm/s'
    with pytest.raises(ValueError, match='consistent'):
        benchmark.validate_metadata(header, {})


def test_legacy_seconds_contract_is_explicit_and_does_not_relax_v2(benchmark):
    header = {'units': {'position': 'cm', 'velocity': 'cm/s'}, 'sample_dt_seconds': 3600.,
              'duration_seconds': 31536000., 'frame': 'ECLIPJ2000', 'observer': 'SSB',
              'abcorr': 'NONE', 'epoch': 'test', 'et_start_seconds_tdb': 0.,
              'bodies': [{'body_id': 'earth', 'spice_target': '399'}]}
    assert benchmark.validate_metadata(header, {}, legacy=True) == .01
    with pytest.raises(ValueError, match='consistent'):
        benchmark.validate_metadata(header, {}, legacy=False)
    header['units']['time'] = 'day'
    with pytest.raises(ValueError, match='consistent'):
        benchmark.validate_metadata(header, {}, legacy=True)
    del header['units']['time']
    header['sample_dt_seconds'] = float('nan')
    with pytest.raises(ValueError, match='consistent'):
        benchmark.validate_metadata(header, {}, legacy=True)


def test_actual_linear_rail_error_is_measured_and_kernel_tampering_fails(tmp_path, monkeypatch, benchmark):
    root = tmp_path/'ephemeris'
    (root/'kernels').mkdir(parents=True)
    entries, identities = [], []
    for filename, payload, kind in (('test.tls', b'KPL/LSK\nDELTET', 'LSK'), ('test.bsp', b'fake SPK fixture', 'SPK')):
        (root/'kernels'/filename).write_bytes(payload)
        entry = {'filename': filename, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(), 'kind': kind}
        entries.append(entry)
        identities.append({'path': filename, 'bytes': len(payload), 'sha256': entry['sha256']})
    manifest = root/'kernels.manifest.json'
    manifest.write_text(json.dumps({'schema': 'cde2.ephemeris-kernels.v1', 'kernels': entries}))
    monkeypatch.setattr(benchmark, 'MANIFEST', manifest)
    calls = []
    class Spice:
        def kclear(self): pass
        def spkobj(self, path): return [399]
        def furnsh(self, path): calls.append(Path(path).name)
        def namfrm(self, frame): return 17
        def str2et(self, epoch): return 0.
        def tkvrsn(self, kind): return 'test-oracle'
        def spkezr(self, target, et, frame, correction, observer):
            assert (target, frame, correction, observer) == ('399', 'ECLIPJ2000', 'NONE', 'SSB')
            return [et*et, 0, 0, 2*et, 0, 0], 0.
    monkeypatch.setitem(sys.modules, 'spiceypy', Spice())
    header = {'frame_count': 3, 'body_count': 1, 'sample_dt_seconds': 10., 'duration_seconds': 20.,
              'interpolation': 'linear-v1', 'units': {'position': 'cm', 'velocity': 'cm/s'},
              'frame': 'ECLIPJ2000', 'observer': 'SSB', 'abcorr': 'NONE', 'epoch': 'test', 'et_start_seconds_tdb': 0.,
              'bodies': [{'body_id': 'earth', 'spice_target': '399'}],
              'source': {'tls': 'test.tls', 'bsp_load_order': ['test.bsp'],
                         'input_files': {'tls': identities[0], 'bsp': [identities[1]]}}}
    encoded = json.dumps(header).encode()
    rail = tmp_path/'adopted.trk'
    rail.write_bytes(b'CDE2TRK1'+struct.pack('<I', len(encoded))+encoded+b''.join(
        struct.pack('<6d', t*t*100000., 0., 0., 2*t*100000., 0., 0.) for t in (0., 10., 20.)))
    original = rail.read_bytes()
    spec = {'id': 'actual-linear', 'kind': 'ephemeris', 'rail_path': str(rail), 'ephemeris_root': str(root), 'max_probes': 32}
    result = benchmark.run_case(spec, tmp_path/'report', time.monotonic()+10)
    assert result['execution_status'] == 'completed'
    assert result['checks']['accuracy']['status'] == 'measured'
    assert result['actual']['interpolation'] == 'linear-v1'
    assert result['actual']['time_unit'] == 's' and 'CDE2TRK1 legacy' in result['actual']['time_unit_source']
    assert result['metrics']['body_errors'][0]['position_m']['max'] > 20000
    assert result['actual']['checked_times'] <= 32 and result['actual']['duration_s'] == 20.
    assert calls == ['test.tls', 'test.bsp'] and rail.read_bytes() == original
    assert result['checks']['acceleration']['status'] == 'not_evaluated'
    (root/'kernels/test.bsp').write_bytes(b'different SPK fixture')
    failed = benchmark.run_case(spec, tmp_path/'tampered', time.monotonic()+10)
    assert failed['execution_status'] == 'failed'
    assert failed['checks']['accuracy']['status'] != 'passed'
    assert 'SHA-256 mismatch' in failed['checks']['correctness']['reason']
