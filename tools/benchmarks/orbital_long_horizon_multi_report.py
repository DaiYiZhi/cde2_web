"""Offline multi-trajectory evidence summary; missing results never become latency samples."""
from __future__ import annotations

import argparse
from bisect import bisect_right
import json
import math
from pathlib import Path

from orbital_running_report import distribution, read


def lines(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def validate_preview(request, packets, body_count, start):
    """Require one complete, contiguous generation and the original horizon."""
    rows = [p for p in packets if p.get('request_id') == request['request_id']]
    failures = [p for p in rows if p.get('ok') is False]
    if failures:
        return dict(complete=False, outcome='rejected', codes=sorted({p.get('code') or 'unknown' for p in failures}))
    chunks = [p for p in rows if (p.get('trajectory') or {}).get('kind') == 'chunk']
    finals = [p for p in rows if (p.get('trajectory') or {}).get('kind') == 'final']
    if len(finals) != 1:
        return dict(complete=False, outcome='missing_terminal', chunks=len(chunks))
    generation, ids, count = None, None, 0
    for sequence, row in enumerate(chunks):
        part = row['trajectory']
        if (part['sequence'] != sequence or part['start_index'] != count or row['points'] <= 0
                or len(part['body_ids']) != body_count):
            return dict(complete=False, outcome='invalid_chunk_order_or_entities')
        if generation is not None and (part['generation'] != generation or part['body_ids'] != ids):
            return dict(complete=False, outcome='mixed_generation_or_entities')
        generation, ids = part['generation'], part['body_ids']
        count += row['points']
    final = finals[0]
    part = final['trajectory']
    expected_end = start+request['horizon_s']
    if (not final['complete'] or count != request['samples'] or part['total_points'] != count
            or part['sequence'] != len(chunks) or part['generation'] != generation or part['body_ids'] != ids
            or len(chunks) == 0 or abs(chunks[0]['coverage'][0]-start) > 1e-5
            or abs(chunks[-1]['coverage'][1]-expected_end) > 1e-5
            or any(abs(a-b) > 1e-5 for a,b in zip(part['coverage'], (start,expected_end)))):
        return dict(complete=False, outcome='clipped_or_inconsistent_terminal', received_points=count)
    return dict(complete=True, outcome='complete', chunks=len(chunks), points=count, body_count=len(ids),
                body_ids=ids, generation=generation, coverage=part['coverage'], final_at=final['begin'])


def validate_future(row, case):
    if row['horizon'] != case['horizon'] or not row['trails']:
        return False
    ids = {t['id'] for t in row['trails']}
    expected = 28+case['ships'] if case['all_tracks'] else case['ships']+1
    required = {'earth', *(f'multi_ship_{i}' for i in range(case['ships']))}
    return (len(ids) == expected and required <= ids
            and all(t['count'] == case['samples'] and abs(t['first']-row['t0']) < 1e-5
                    and abs(t['last']-(row['t0']+case['horizon'])) < 1e-5 for t in row['trails']))


def summarize(root):
    browser = read(root/'result.json')
    case = browser['case']
    authority, feed = lines(root/'authority.jsonl'), lines(root/'feed.jsonl')
    batches = lines(root/'browser.jsonl')
    rows = [row for batch in batches for row in batch['rows']]
    commands = [row for batch in batches for row in batch['commands']]
    observer = [row for batch in lines(root/'observer.jsonl') for row in batch['rows']]
    observed_ids = {row['request']['request_id'] for row in observer}
    observer.extend(row for row in browser.get('pending',[]) if row['request']['request_id'] not in observed_ids)
    # A resource stop still preserves the tail. Exported rows are not double-counted.
    tail = lines(root/'failure-browser.json')
    if tail:
        rows.extend(tail[-1]['rows'])
        commands.extend(tail[-1]['commands'])
    clock = min(browser['clock'], key=lambda r:r['after']-r['before'])
    offset = clock['server_monotonic']-(clock['before']+clock['after'])/2000
    uncertainty = (clock['after']-clock['before'])/2
    began = browser['input']['at']
    rows = [r for r in rows if r['at'] >= began]
    viewers = [r for r in rows if r['kind'] == 'viewer']
    draws = [r for r in rows if r['kind'] == 'draw']
    preview_commands = [r for r in commands if r['packet'].get('command') == 'maneuver.preview' and r['at'] >= began]
    previews = []
    for command in preview_commands:
        request = command['packet']
        handled = next((r for r in authority if r['kind']=='service_handle'
                        and (r.get('request') or {}).get('request_id')==request['request_id']), None)
        observed = next((r for r in observer if r['request']['request_id']==request['request_id']), None)
        outcome = validate_preview(request, feed, 28+case['ships'], handled['request_time']) if handled else dict(complete=False,outcome='not_handled')
        metric = dict(request_id=request['request_id'], revision=request['edit_revision'], sent=command['at'], **outcome)
        if observed and outcome['complete']:
            metric.update(first_geometry_ms=observed['first_geometry']-command['at'] if observed.get('first_geometry') else None,
                          first_frame_ms=observed['first_frame']-command['at'] if observed.get('first_frame') else None,
                          full_frame_ms=observed.get('full_frame',command['at'])-command['at'] if observed.get('full_frame') else None,
                          displayed_revision=(observed.get('display') or {}).get('revision'),
                          visible_complete=bool(observed.get('full_frame')),
                          main_callbacks_ms=distribution(p['end']-p['at'] for p in observed['main']))
        else:
            metric.update(visible_complete=False,full_frame_ms=None)
        previews.append(metric)
    bg = []
    for ws in [r for r in rows if r['kind'] == 'future_ws']:
        source = next((r for r in authority if r['kind']=='sink_future' and r.get('trajectory_id')==ws['id']), None)
        arrived = next((r for r in feed if r['kind']=='future_feed' and r.get('trajectory_id')==ws['id']), None)
        submitted = next((r for r in authority if r['kind']=='prediction_submit' and r['request'].get('_future_packet')),None)
        frame = next((r for r in viewers if r.get('future_id')==ws['id'] and r['segments']),None)
        draw = next((r for r in draws if frame and (r.get('frame') or {}).get('future_id')==ws['id']
                     and r.get('frame_version') == r['frame']['version'] and r['at'] >= frame['at']),None)
        valid = bool(source and arrived and validate_future(source,case)
                     and source['trails']==arrived['trails']==ws['trails'] and source['bytes']==arrived['bytes']==ws['bytes'])
        row = dict(complete=valid,trajectory_id=ws['id'],body_count=len(ws['trails']),
                   body_ids=[t['id'] for t in ws['trails']],points=sum(t['count'] for t in ws['trails']),
                   bytes=ws['bytes'],t0=ws['t0'],horizon=ws['horizon'],dt=ws['dt'],
                   visible=bool(draw),first_display_points=frame['segments'] if frame else None,
                   source_to_feed_ms=(arrived['begin']-source['begin'])*1000 if source and arrived else None,
                   feed_to_ws_estimate_ms=ws['at']+1000*(offset-arrived['begin']) if arrived else None,
                   ws_to_viewer_ms=frame['at']-ws['at'] if frame else None,
                   viewer_to_draw_ms=draw['end']-frame['at'] if draw else None,
                   input_to_draw_ms=draw['end']-began if draw else None,
                   producer_ready_ms=(source['begin']-submitted['begin'])*1000 if source and submitted else None)
        bg.append(row)
    submissions = [r for r in authority if r['kind']=='prediction_submit']
    jobs = []
    for submitted in submissions:
        data = lines(root/f"worker-{submitted['pid']}.jsonl")
        starts = [r for r in data if r['kind']=='begin' and r.get('generation')==submitted['generation']]
        if not starts:
            continue
        following = next((r['at'] for r in data if r['kind']=='begin' and r['at']>starts[0]['at']),math.inf)
        end = next((r for r in data if r['kind']=='calculated' and starts[0]['at']<=r['at']<following),None)
        request = submitted['request']
        jobs.append(dict(kind='future' if '_future_packet' in request else request.get('command'),
                         request_id=request.get('request_id'),pid=submitted['pid'],generation=submitted['generation'],
                         begin=submitted['begin'],end=end['at'] if end else None,
                         calculation=end))
    first_future = next((r for r in jobs if r['kind']=='future'),None)
    first_preview = next((r for r in jobs if r['kind']=='maneuver.preview'),None)
    overlap = None
    if first_future and first_preview and first_future['end'] and first_preview['end']:
        overlap=max(0,min(first_future['end'],first_preview['end'])-max(first_future['begin'],first_preview['begin']))*1000
    emitted = {}
    for r in authority:
        if r['kind']=='sink_write' and r['type']=='snapshot':
            emitted.setdefault(round(r['sim_time'],9),[]).append(r['begin'])
    ages=[]
    for r in viewers:
        observed=r['at']/1000+offset
        timestamps=emitted.get(round(r['sim_time'],9),[])
        index=bisect_right(timestamps,observed)-1
        if index>=0: ages.append((observed-timestamps[index])*1000)
    phases={}
    for phase in ('concurrent','zoom-out','inertial','earth-restored'):
        frames=[r for r in viewers if r['phase']==phase and r.get('future_id') and r['segments']]
        rendered=[r for r in draws if r['phase']==phase and (r.get('frame') or {}).get('future_id')]
        phases[phase]=dict(viewer_frames=len(frames),draw_callbacks=len(rendered),
            worker_task_to_post_ms=distribution(r['worker_task_to_post_ms'] for r in frames if r.get('worker_task_to_post_ms') is not None),
            worker_timer_to_post_ms=distribution(r['worker_task_to_post_ms'] for r in frames if r.get('worker_input')=='timer'),
            worker_to_main_ms=distribution(r['worker_to_main_ms'] for r in frames if r.get('worker_to_main_ms') is not None),
            main_callback_ms=distribution(r['main_callback_ms'] for r in frames),
            draw_callback_ms=distribution(r['callback_ms'] for r in rendered),
            future_transfer_bytes=sum(r['future_bytes'] for r in frames),
            webgl_upload_bytes=sum(r['upload_bytes'] for r in rendered),
            upload_bytes_per_draw=distribution(r['upload_bytes'] for r in rendered),
            upload_api_cpu_ms=sum(r['upload_cpu_ms'] for r in rendered),
            distinct_future_ids=len({r['future_id'] for r in frames}))
    authority_window=[r for r in authority if r['at']>=began/1000+offset]
    advances=[r for r in authority_window if r['kind']=='advance' and r['method']=='advance_to_boundary']
    resource_samples=lines(root/'resources.jsonl')
    return dict(case=case,evidence=str(root),failure=browser.get('failure'),browser_errors=browser['errors'],
        observation_completed=not browser.get('failure') and bool(browser.get('end')),
        measured_wall_s=browser['end']['now']-browser['start']['at'] if browser.get('end') else None,
        clock_uncertainty_ms=uncertainty,initial_epoch=read(root/'fixture.json')['setup_time'],
        background=bg,previews=previews,jobs=jobs,first_job_overlap_ms=overlap,phases=phases,
        future_admissions=[r for r in authority if r['kind']=='future_request'],
        tcp_failures=[r for r in authority if r['kind']=='tcp_failure'],
        authority_advance_ms=distribution(r['elapsed_ms'] for r in advances),
        authority_interval_ms=distribution((b['begin']-a['begin'])*1000 for a,b in zip(advances,advances[1:])),
        telemetry_source_to_main_estimate_ms=distribution(ages),telemetry_matched=len(ages),telemetry_frames=len(viewers),
        long_tasks_ms=distribution(r['duration'] for r in rows if r['kind']=='longtask'),
        browser_sampled_heap_max_bytes=max(r['heap_bytes'] for r in browser['resources']),
        browser_sampled_dom_max=max(r['nodes'] for r in browser['resources']),
        streamer_sampled_rss_max_bytes=max((sum(p.get('Rss_kib',0) for p in r['streamer_tree'])*1024 for r in resource_samples),default=0),
        cleanup=read(root/'cleanup.json'),exit=read(root/'exit.json'),gpu=(browser.get('snapshot') or browser.get('failure_snapshot') or {}).get('gpu'),
        final_snapshot=browser.get('snapshot') or browser.get('failure_snapshot'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots',nargs='+',type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    cases,excluded=[],[]
    seen=set()
    for matrix in args.roots:
        for root in sorted(p for p in matrix.iterdir() if p.is_dir()):
            if not (root/'result.json').exists() or not read(root/'result.json').get('input'):
                excluded.append(dict(path=str(root),reason='no measured input; setup interrupted or failed'))
                continue
            case=read(root/'result.json')['case']['id']
            if case in seen:
                raise ValueError('Duplicate measured case; do not select a better run')
            seen.add(case)
            cases.append(summarize(root))
    output=dict(schema='cde2.long-horizon-multi.summary.v1',cases=cases,excluded=excluded,
        interpretation=[
            'One diagnostic observation per case, not independent repeated performance samples or an adoption A/B.',
            'Worker task-to-post includes decode/configure when applicable; timer-to-post mostly bounds viewer construction, not isolated kernel time.',
            'Main callback excludes subsequent Vue flush. Draw callback includes renderer submission; it is not GPU completion or display scanout.',
            'WebGL upload bytes cover all scene buffers. future_transfer_bytes cover future geometry only. Do not add overlapping timing intervals.',
            'Cross-process latency uses the minimum-RTT clock estimate with the reported uncertainty.',
            'A complete background result requires original coverage, all selected entities, and matching source/feed/WebSocket metadata.',
            'Preview failure or missing terminal has no latency value. All backend gravity sources remain active even when display admission omits tracks.',
            'Headless SwiftShader results do not establish hardware-GPU frame rate, physical accuracy or long-term leak freedom.',
        ])
    with args.output.open('x') as file:
        json.dump(output,file,indent=2,allow_nan=False)
    print(json.dumps(dict(output=str(args.output),cases=len(cases),excluded=len(excluded))))


if __name__=='__main__':
    main()
