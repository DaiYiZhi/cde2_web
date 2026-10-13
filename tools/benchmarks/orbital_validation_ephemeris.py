"""Read-only validation of the selected production Rail against its CSPICE inputs.

No kernel download, rail generation, adoption, config migration or fallback to a
candidate interpolation is permitted here. A missing reference is not a pass.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import statistics
import time


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'third_party/ephemeris/kernels.manifest.json'


class ReferenceUnavailable(RuntimeError):
    """Required read-only inputs cannot be identified unambiguously."""


def _digest(path, deadline):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024*1024):
            if time.monotonic() >= deadline:
                raise TimeoutError('deadline while validating kernel identity')
            value.update(chunk)
    return value.hexdigest()


def _filename(value):
    return str(value).replace('\\', '/').rsplit('/', 1)[-1]


def select_rail(spec):
    """Use an explicit file, the active v4 config, or exactly one durable Rail."""
    if spec.get('rail_path'):
        path = Path(spec['rail_path'])
        if not path.is_file():
            raise ReferenceUnavailable('explicit Rail is missing: '+str(path))
        return path, 'explicit rail_path'
    if not spec.get('data_root'):
        raise ReferenceUnavailable('no rail_path or data_root was supplied')
    data = Path(spec['data_root'])
    config_path = spec.get('operator_config_path')
    if config_path:
        path = Path(config_path)
        if path.is_file():
            payload = json.loads(path.read_text(encoding='utf-8'))
            if payload.get('schemaVersion') != 4:
                raise ReferenceUnavailable('active operator config is not schema v4; no migration is performed')
            config = payload.get('config', {})
            streamer, jolt = config.get('streamer', {}), config.get('jolt', {})
            active = set()
            for enabled, part in ((streamer.get('source') == 'rails', streamer), (jolt.get('mode') == 'rails', jolt)):
                if enabled and part.get('railsPath'):
                    name = part['railsPath'].replace('\\', '/')
                    candidate = Path(name)
                    if not candidate.is_absolute():
                        if not name.startswith('data/rails/'):
                            raise ReferenceUnavailable('active config uses an unresolved relative Rail path')
                        candidate = data / name.removeprefix('data/')
                    active.add(candidate.resolve())
            if len(active) > 1:
                raise ReferenceUnavailable('active streamer and Jolt use different Rails')
            if active:
                selected = next(iter(active))
                if not selected.is_file():
                    raise ReferenceUnavailable('active Rail does not exist: '+str(selected))
                return selected, 'active operator config: '+str(path)
    candidates = sorted(path for path in (data/'rails').rglob('*.trk') if path.is_file())
    if len(candidates) != 1:
        raise ReferenceUnavailable(f'expected one durable Rail; found {len(candidates)} under {data / "rails"}')
    return candidates[0], 'only Rail under data_root/rails (active configuration not established)'


def validate_metadata(header, spec, *, legacy=False):
    units = header.get('units', {})
    position = units.get('position')
    legacy_seconds = (legacy and 'time' not in units and all(
        isinstance(header.get(key), (int, float)) and not isinstance(header[key], bool)
        and math.isfinite(header[key]) and header[key] > 0
        for key in ('sample_dt_seconds', 'duration_seconds')))
    if (position not in ('cm', 'm', 'km') or units.get('velocity') != position+'/s'
            or (units.get('time') != 's' and not legacy_seconds)):
        raise ValueError('Rail must declare consistent cm/m/km, matching velocity units and seconds')
    if any(not isinstance(header.get(key), str) or not header[key] for key in ('frame', 'observer', 'abcorr', 'epoch')):
        raise ValueError('Rail is missing explicit frame/observer/abcorr/epoch')
    for key in ('frame', 'observer', 'abcorr'):
        if key in spec and spec[key] != header[key]:
            raise ValueError('requested '+key+' differs from the adopted Rail')
    if header['abcorr'] != 'NONE':
        raise ValueError('dynamical Rail comparison requires geometric abcorr=NONE')
    epoch = header.get('et_start_seconds_tdb')
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)) or not math.isfinite(epoch):
        raise ValueError('Rail must declare a finite TDB ET epoch')
    bodies = header.get('bodies', [])
    ids = [body.get('body_id') for body in bodies]
    if not bodies or len(set(ids)) != len(ids) or any(not body.get('body_id') or not body.get('spice_target') for body in bodies):
        raise ValueError('Rail bodies need unique ids and explicit SPICE targets')
    return {'cm': .01, 'm': 1., 'km': 1000.}[position]


def held_out_times(table, spec):
    start = float(spec.get('start_s', table.start))
    duration = float(spec.get('duration_s', table.end-start))
    count = spec.get('max_probes', 4096)
    if isinstance(count, bool) or not isinstance(count, int) or not 16 <= count <= 1000000:
        raise ValueError('max_probes must be an integer in [16,1000000]')
    if not math.isfinite(start) or not math.isfinite(duration) or duration <= 0:
        raise ValueError('ephemeris interval must be finite and positive')
    end = start+duration
    if start < table.start or end > table.end or end <= start:
        raise ValueError('requested ephemeris interval exceeds Rail coverage; it is not silently clipped')
    if not math.isfinite(table.sample_dt) or table.sample_dt <= 0 or table.frame_count < 2:
        raise ValueError('ephemeris validation requires at least two positive-spaced Rail frames')
    points = {start, end}
    first = max(0, math.ceil((start-table.start)/table.sample_dt))
    last = min(table.frame_count-1, math.floor((end-table.start)/table.sample_dt))
    knot_count = min(32, max(1, count//12), max(0, last-first+1))
    for i in range(knot_count):
        index = first if knot_count == 1 else first+round(i*(last-first)/(knot_count-1))
        knot = table.end if index == table.frame_count-1 else table.start+index*table.sample_dt
        for value in (math.nextafter(knot, -math.inf), knot, math.nextafter(knot, math.inf)):
            if start <= value <= end:
                points.add(value)
    available = count-len(points)
    # Asymmetric held-out fractions across the complete requested span. These
    # are not generated by the Rail knot grid or the production interpolator.
    for i in range(available):
        value = start+duration*(i+.3819660112501051)/available
        if start < value < end:
            points.add(value)
    return sorted(points), {'start_s': start, 'duration_s': duration, 'end_s': end, 'max_probes': count}


def verify_kernels(header, root, spice, deadline):
    catalog = json.loads(MANIFEST.read_text(encoding='utf-8'))
    if catalog.get('schema') != 'cde2.ephemeris-kernels.v1':
        raise ValueError('unsupported authoritative kernel manifest')
    entries = {entry['filename']: entry for entry in catalog['kernels']}
    source = header.get('source', {})
    inputs = source.get('input_files', {})
    if not source.get('bsp_load_order') or not source.get('tls') or not inputs.get('tls') or not inputs.get('bsp'):
        raise ReferenceUnavailable('Rail does not record a reproducible kernel load order and content identities')
    declarations = {_filename(item['path']): item for item in [inputs['tls'], *inputs['bsp']]}
    order = [_filename(source['tls']), *map(_filename, source['bsp_load_order'])]
    if len(set(order)) != len(order) or set(order) != set(declarations):
        raise ValueError('Rail kernel load order differs from its declared input identities')
    provenance = []
    for name in order:
        if name not in entries:
            raise ValueError('Rail kernel is absent from authoritative manifest: '+name)
        entry, declared = entries[name], declarations[name]
        if declared.get('sha256') != entry['sha256'] or declared.get('bytes') != entry['bytes']:
            raise ValueError('Rail kernel identity differs from authoritative manifest: '+name)
        path = root/'kernels'/name
        if not path.is_file():
            raise ReferenceUnavailable('kernel is missing: '+str(path))
        before = path.stat()
        actual_hash = _digest(path, deadline)
        after = path.stat()
        if before.st_size != entry['bytes'] or actual_hash != entry['sha256']:
            raise ValueError('kernel byte count or SHA-256 mismatch: '+name)
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise ValueError('kernel changed during verification: '+name)
        objects = []
        if entry['kind'] == 'SPK':
            objects = list(map(int, spice.spkobj(str(path))))
            if not objects:
                raise ValueError('kernel has no SPK objects: '+name)
        elif entry['kind'] == 'LSK':
            text = path.read_text(encoding='ascii')
            if 'KPL/LSK' not in text or 'DELTET' not in text:
                raise ValueError('invalid LSK structure: '+name)
        else:
            raise ValueError('unsupported declared kernel kind: '+entry['kind'])
        spice.furnsh(str(path))
        provenance.append({'filename': name, 'sha256': actual_hash, 'bytes': before.st_size,
                           'kind': entry['kind'], 'spk_objects': objects})
    return provenance


def _summary(values):
    values = sorted(values)
    return {'max': values[-1], 'p95': values[math.ceil(.95*len(values))-1], 'median': statistics.median(values)}


def _status(position, velocity, budget):
    if budget is None:
        return 'measured'
    for key in ('position_max_m', 'velocity_max_m_s'):
        if key not in budget or not isinstance(budget[key], (int, float)) or not math.isfinite(budget[key]) or budget[key] < 0:
            raise ValueError('accuracy budget must explicitly specify finite nonnegative position and velocity maxima')
    for name, measured, unit in (('position', position, 'm'), ('velocity', velocity, 'm_s')):
        for quantile in ('max', 'p95'):
            key = f'{name}_{quantile}_{unit}'
            if key in budget and measured[quantile] > budget[key]:
                return 'failed'
    return 'passed'


def run_case(spec, output_dir, deadline):
    from cde2.streams.rail_table import RailTable
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    start_wall = time.monotonic()
    result = {'id': spec['id'], 'category': 'ephemeris', 'execution_status': 'completed', 'requested': spec,
              'actual': {}, 'checks': {'accuracy': {'status': 'not_evaluated'},
                                      'correctness': {'status': 'not_evaluated'}}, 'metrics': {}, 'artifacts': []}
    table = None
    spice = None
    completed = 0
    try:
        rail, selection = select_rail(spec)
        if not spec.get('ephemeris_root'):
            raise ReferenceUnavailable('no ephemeris_root was supplied')
        try:
            import spiceypy as spice
        except ImportError as exc:
            raise ReferenceUnavailable('spiceypy is unavailable') from exc
        table = RailTable(rail, verify_all=True)
        header = table.header
        scale = validate_metadata(header, spec, legacy=not table.hermite)
        time_unit_source = ('explicit units.time=s' if header['units'].get('time') == 's' else
                            'CDE2TRK1 legacy sample_dt_seconds/duration_seconds contract')
        times, interval = held_out_times(table, spec)
        result['actual'].update(rail_path=str(rail), selection=selection, interpolation=table.interpolation,
                                rail_descriptor=table.descriptor.to_dict(), requested_interval=interval,
                                checked_bodies=0, checked_times=0, time_unit='s', time_unit_source=time_unit_source)
        spice.kclear()
        provenance = verify_kernels(header, Path(spec['ephemeris_root']), spice, deadline)
        if spice.namfrm(header['frame']) == 0:
            raise ValueError('Rail frame is unknown to the loaded CSPICE kernels')
        epoch = float(header['et_start_seconds_tdb'])
        if abs(float(spice.str2et(header['epoch']))-epoch) > max(math.ulp(epoch)*2, 1e-9):
            raise ValueError('Rail UTC epoch and TDB ET epoch disagree')
        result['reference'] = {'oracle': 'direct CSPICE state from the Rail kernel identities and load order',
                               'kernel_manifest_sha256': _digest(MANIFEST, deadline), 'kernels': provenance,
                               'spice_version': spice.tkvrsn('TOOLKIT'), 'frame': header['frame'],
                               'observer': header['observer'], 'abcorr': header['abcorr'],
                               'et_start_seconds_tdb': epoch, 'state_units': 'm and m/s',
                               'time_unit_source': time_unit_source,
                               'scope': 'actual selected Rail interpolation; no candidate generation or adoption'}
        errors = {body['body_id']: {'p': [], 'v': [], 'max_p': -1., 'max_v': -1.,
                                   'max_position_time_s': None, 'max_velocity_time_s': None}
                  for body in table.bodies}
        raw = output_dir/'errors.jsonl'
        progress = output_dir/'progress.jsonl'
        result['artifacts'] = [{'kind': 'error_time_series', 'path': str(raw)}, {'kind': 'progress', 'path': str(progress)}]
        plot = []
        with raw.open('x', encoding='utf-8') as stream, progress.open('x', encoding='utf-8') as journal:
            for t in times:
                if time.monotonic() >= deadline:
                    raise TimeoutError('deadline before all ephemeris queries completed')
                measured = table.sample(t)
                max_p, max_v = 0., 0.
                for body, state in zip(table.bodies, measured):
                    truth, _ = spice.spkezr(body['spice_target'], epoch+t, header['frame'], header['abcorr'], header['observer'])
                    actual_si, truth_si = [float(v)*scale for v in state], [float(v)*1000 for v in truth]
                    if not all(math.isfinite(v) for v in actual_si+truth_si):
                        raise ValueError('nonfinite ephemeris state')
                    p, v = math.dist(actual_si[:3], truth_si[:3]), math.dist(actual_si[3:], truth_si[3:])
                    values = errors[body['body_id']]
                    if p > values['max_p']:
                        values['max_position_time_s'] = t
                        values['max_p'] = p
                    if v > values['max_v']:
                        values['max_velocity_time_s'] = t
                        values['max_v'] = v
                    values['p'].append(p); values['v'].append(v)
                    max_p, max_v = max(max_p, p), max(max_v, v)
                    stream.write(json.dumps({'time_s': t, 'body_id': body['body_id'], 'position_error_m': p,
                                             'velocity_error_m_s': v, 'candidate_si': actual_si, 'reference_si': truth_si}, allow_nan=False)+'\n')
                stream.flush()
                completed += 1
                plot.append({'time_s': t, 'position_error_m': max_p, 'velocity_error_m_s': max_v})
                result['actual'].update(checked_bodies=table.body_count, checked_times=completed, start_s=times[0], end_s=t)
                journal.write(json.dumps({'wall_time_s': time.monotonic()-start_wall, 'checked_times': completed,
                                          'checked_bodies': table.body_count, 'last_time_s': t})+'\n')
                journal.flush()
        body_errors = []
        for body_id, values in errors.items():
            p, v = _summary(values['p']), _summary(values['v'])
            budget = spec.get('body_budgets', {}).get(body_id, spec.get('accuracy_budget'))
            body_errors.append({'body_id': body_id, 'position_m': p, 'velocity_m_s': v,
                                'max_position_time_s': values['max_position_time_s'],
                                'max_velocity_time_s': values['max_velocity_time_s'],
                                'accuracy_status': _status(p, v, budget), 'budget': budget})
        statuses = {row['accuracy_status'] for row in body_errors}
        status = 'failed' if 'failed' in statuses else 'passed' if statuses == {'passed'} else 'measured'
        result['checks'] = {'accuracy': {'status': status, 'oracle': result['reference']['oracle'],
                                        'scope': 'finite held-out CSPICE state queries, not a continuous error bound'},
                            'correctness': {'status': 'passed', 'reason': 'identities, units, epochs and complete requested coverage verified'},
                            'acceleration': {'status': 'not_evaluated', 'reason': 'Rail/CSPICE expose states; no equivalent acceleration oracle was measured'}}
        result['metrics'].update(error_samples=plot, body_errors=body_errors)
        result['actual']['duration_s'] = times[-1]-times[0]
    except ReferenceUnavailable as exc:
        result['checks']['accuracy'] = {'status': 'not_evaluated', 'reason': str(exc)}
        result['checks']['correctness'] = {'status': 'inconclusive', 'reason': str(exc)}
    except TimeoutError as exc:
        result['execution_status'] = 'timeout'
        result['checks']['accuracy'] = {'status': 'inconclusive', 'reason': str(exc)}
    except Exception as exc:
        result['execution_status'] = 'failed'
        result['checks']['correctness'] = {'status': 'failed', 'reason': f'{type(exc).__name__}: {exc}'}
    finally:
        if table is not None:
            table.close()
        if spice is not None:
            spice.kclear()
        result['metrics']['elapsed_s'] = time.monotonic()-start_wall
    return result
