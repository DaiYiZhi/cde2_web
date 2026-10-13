"""Standalone evidence report: escaped HTML and inline SVG, no plotting runtime.

The renderer never computes acceptance from execution success. Missing checks
and missing samples remain visible, including partially written JSONL evidence.
"""
from __future__ import annotations

from collections import Counter
import html
import json
import math
from pathlib import Path


COLORS = ('#087f8c', '#b54708', '#6549ad', '#147d36', '#bf3660', '#3066be')
SUCCESS = {'complete', 'completed', 'ok', 'passed'}


def _escape(value):
    return html.escape(str(value), quote=True)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _display_status(case, check):
    value = case.get('checks', {}).get(check, {})
    status = value.get('status', 'not_evaluated')
    if status == 'passed' and check == 'accuracy' and not value.get('oracle'):
        return 'not_evaluated (missing oracle)'
    if status == 'passed' and case.get('execution_status') not in SUCCESS:
        return 'incomplete (execution did not complete)'
    return str(status)


def _artifacts(case):
    artifacts = case.get('artifacts', [])
    if isinstance(artifacts, dict):
        artifacts = [{'kind': key, 'path': value} if isinstance(value, str) else {'kind': key, **value}
                     for key, value in artifacts.items() if isinstance(value, (str, dict))]
    result = [item for item in artifacts if isinstance(item, dict)]
    # A parent-killed worker may have written progress/raw rows but no result.
    # The runner still supplies its owned artifact directory and file digests.
    if case.get('artifact_dir'):
        folder = Path(case['artifact_dir'])
        for filename, kind in (('errors.jsonl', 'error_time_series'), ('progress.jsonl', 'resources'),
                               ('backend-progress.jsonl', 'resources')):
            candidate = folder/filename
            if candidate.is_file() and not any(item.get('path') == str(candidate) for item in result):
                result.append({'kind': kind, 'path': str(candidate)})
    return result


def _samples(case, metric, kinds, directory, warnings):
    rows = case.get('metrics', {}).get(metric)
    if isinstance(rows, list) and rows and metric != 'resource_samples':
        return [row for row in rows if isinstance(row, dict)]
    for artifact in _artifacts(case):
        if artifact.get('kind') not in kinds or not isinstance(artifact.get('path'), str):
            continue
        path = Path(artifact['path'])
        if not path.is_absolute():
            path = directory / path
        try:
            if path.suffix == '.jsonl':
                result = []
                with path.open(encoding='utf-8') as stream:
                    for line_number, line in enumerate(stream, 1):
                        if not line.strip():
                            continue
                        try:
                            value = json.loads(line)
                        except json.JSONDecodeError:
                            warnings.append(f'{case.get("id")}: incomplete/invalid JSONL line {line_number} in {path.name}')
                            continue
                        if isinstance(value, dict):
                            result.append(value)
                        # Keep report generation bounded during an overnight run.
                        if len(result) > 8192:
                            result = result[::2]
                return result
            value = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
        except (OSError, ValueError) as exc:
            warnings.append(f'{case.get("id")}: evidence unavailable: {path.name}: {exc}')
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _series(label, rows, x_key, y_key, divisor=1.):
    points = [(float(row[x_key]), float(row[y_key])/divisor) for row in rows
              if _number(row.get(x_key)) and _number(row.get(y_key))]
    return label, sorted(points)


def _plot(title, x_label, y_label, series):
    series = [(label, points) for label, points in series if points]
    if not series:
        return f'<section class="chart"><h3>{_escape(title)}</h3><p class="empty">not_evaluated — No finite samples were recorded.</p></section>'
    all_points = [point for _, points in series for point in points]
    x_min = min(p[0] for p in all_points)
    x_max = max(p[0] for p in all_points)
    y_min = min(0., min(p[1] for p in all_points))
    y_max = max(p[1] for p in all_points)
    if x_min == x_max:
        x_max = x_min+max(1., abs(x_min)*.05)
    if y_min == y_max:
        y_max = y_min+1.
    width, height = 880, 330
    left, right, top, bottom = 96, 25, 20, 62
    plot_w, plot_h = width-left-right, height-top-bottom

    def point(x, y):
        return left+(x-x_min)/(x_max-x_min)*plot_w, top+(y_max-y)/(y_max-y_min)*plot_h

    svg = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{_escape(title)}">',
           f'<title>{_escape(title)}</title>']
    for i in range(5):
        fraction = i/4
        x = x_min+(x_max-x_min)*fraction
        y = y_min+(y_max-y_min)*fraction
        px, _ = point(x, 0)
        _, py = point(0, y)
        svg.extend((f'<line x1="{px:.2f}" y1="{top}" x2="{px:.2f}" y2="{top+plot_h}" class="grid"/>',
                    f'<line x1="{left}" y1="{py:.2f}" x2="{left+plot_w}" y2="{py:.2f}" class="grid"/>',
                    f'<text x="{px:.2f}" y="{top+plot_h+24}" text-anchor="middle">{x:.4g}</text>',
                    f'<text x="{left-12}" y="{py+4:.2f}" text-anchor="end">{y:.4g}</text>'))
    svg.extend((f'<text x="{left+plot_w/2}" y="{height-9}" text-anchor="middle">{_escape(x_label)}</text>',
                f'<text transform="translate(20 {top+plot_h/2}) rotate(-90)" text-anchor="middle">{_escape(y_label)}</text>'))
    legend = []
    for index, (label, points) in enumerate(series):
        color = COLORS[index % len(COLORS)]
        if len(points) > 2000:
            # Each bin preserves its extrema; single-sample spikes stay visible.
            stride = math.ceil(len(points)/900)
            reduced = [points[0], points[-1]]
            for start in range(0, len(points), stride):
                chunk = points[start:start+stride]
                reduced.extend((min(chunk, key=lambda p: p[1]), max(chunk, key=lambda p: p[1])))
            points = sorted(set(reduced))
        coords = ' '.join(f'{px:.2f},{py:.2f}' for px, py in (point(*p) for p in points))
        svg.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="1.7"><title>{_escape(label)}</title></polyline>')
        if len(points) == 1:
            px, py = point(*points[0])
            svg.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="4" fill="{color}"/>')
        legend.append(f'<span><i style="background:{color}"></i>{_escape(label)}</span>')
    svg.append('</svg>')
    return f'<section class="chart"><h3>{_escape(title)}</h3>{"".join(svg)}<div class="legend">{"".join(legend)}</div></section>'


def _scale_series(cases):
    grouped = {}
    for case in cases:
        metrics, actual = case.get('metrics', {}), case.get('actual', {})
        if case.get('category') not in {'scale', 'scaling', 'capacity', 'output'}:
            continue
        axis = case.get('requested', {}).get('scale_axis', 'spacecraft')
        axis = {'crafts': 'spacecraft', 'sources': 'gravity_sources', 'samples': 'query_times'}.get(axis, axis)
        aliases = {'spacecraft': ('spacecraft', 'spacecraft_count', 'crafts'),
                   'gravity_sources': ('gravity_sources', 'sources', 'source_count'),
                   'query_times': ('query_times_completed', 'sample_count', 'samples'),
                   'output_points': ('output_points', 'samples', 'sample_count')}
        normalized = {key: next((actual[k] for k in names if _number(actual.get(k))), None)
                      for key, names in aliases.items()}
        size = normalized.get(axis)
        elapsed = metrics.get('elapsed_s', metrics.get('wall_time_s'))
        if not _number(elapsed) and _number(metrics.get('elapsed_ms')):
            elapsed = metrics['elapsed_ms']/1000
        if not _number(size) or not _number(elapsed):
            continue
        label = f'{axis} · {case.get("execution_status", "incomplete")}'
        fixed = {key: normalized[key] for key in ('gravity_sources', 'spacecraft', 'query_times')
                 if key != axis and normalized[key] is not None}
        if _number(actual.get('horizon_s')):
            fixed['horizon_s'] = actual['horizon_s']
        label += ' · '+', '.join(f'{key}={value}' for key, value in fixed.items())
        grouped.setdefault(axis, {}).setdefault(label, []).append((float(size), float(elapsed)))
    return grouped


def render_report(report: dict, path: Path) -> None:
    """Write a self-contained report next to JSON evidence supplied by the caller."""
    path = Path(path)
    cases = [case for case in report.get('cases', []) if isinstance(case, dict)]
    warnings, error_position, error_velocity, resources = [], [], [], []
    load_layers = {}
    body, accuracy_statuses = [], []
    for case in cases:
        label = str(case.get('id', 'unnamed'))
        rows = _samples(case, 'error_samples', {'error_time_series'}, path.parent, warnings)
        error_position.append(_series(label, rows, 'time_s', 'position_error_m'))
        error_velocity.append(_series(label, rows, 'time_s', 'velocity_error_m_s'))
        load = _samples(case, 'load_samples', {'load_samples'}, path.parent, warnings)
        layer = case.get('metrics', {}).get('measurement_layer', 'service_result')
        browser = 'frontend' in layer or case.get('category') in {'browser', 'live'}
        label_complete = 'full display geometry + next rAF' if browser else 'complete service result'
        label_first = 'first valid geometry + next rAF' if browser else 'first valid service result'
        load_series = load_layers.setdefault(layer, [])
        load_series.append(_series(label+' · '+label_complete, load, 'offered_rate_hz', 'latest_result_latency_ms'))
        if any('latest_first_valid_latency_ms' in row for row in load):
            load_series.append(_series(label+' · '+label_first, load, 'offered_rate_hz', 'latest_first_valid_latency_ms'))
        resource = _samples(case, 'resource_samples', {'resources', 'progress'}, path.parent, warnings)
        origin = next((row['time_monotonic_s'] for row in resource if _number(row.get('time_monotonic_s'))), None)
        resource = [dict(row) for row in resource]
        for row in resource:
            if 'wall_time_s' not in row and origin is not None and _number(row.get('time_monotonic_s')):
                row['wall_time_s'] = row['time_monotonic_s']-origin
            for part in ('parent', 'worker', 'streamer'):
                if isinstance(row.get(part), dict):
                    row[part+'_rss_bytes'] = row[part].get('rss_bytes')
        resource_keys = ['parent_rss_bytes', 'worker_rss_bytes', 'streamer_rss_bytes', 'cache_bytes']
        if not any('parent_rss_bytes' in row for row in resource):
            resource_keys.append('rss_bytes')
        for key in resource_keys:
            resources.append(_series(label+' · '+key, resource, 'wall_time_s', key, 1024**2))
        accuracy = _display_status(case, 'accuracy')
        nonfinite = any(isinstance(row.get(key), (int, float)) and not math.isfinite(row[key])
                        for row in rows for key in ('position_error_m', 'velocity_error_m_s'))
        if nonfinite:
            warnings.append(label+': nonfinite error evidence was excluded from plots; accuracy is not certified')
            if accuracy != 'failed':
                accuracy = 'inconclusive (nonfinite error evidence)'
        accuracy_statuses.append(accuracy)
        correctness = _display_status(case, 'correctness')
        body.append('<tr>'+''.join(f'<td>{_escape(value)}</td>' for value in (
            label, case.get('category', ''), case.get('execution_status', 'incomplete'), accuracy, correctness))+'</tr>')
    scales = _scale_series(cases)
    charts = [_plot('Error over simulation time — position', 'Simulation time (s)', 'Position error (m)', error_position),
              _plot('Error over simulation time — velocity', 'Simulation time (s)', 'Velocity error (m/s)', error_velocity)]
    if scales:
        for axis, grouped in scales.items():
            charts.append(_plot('Elapsed time versus '+axis, axis+' (actual count)', 'Elapsed time (s)',
                                [(label, sorted(points)) for label, points in grouped.items()]))
    else:
        charts.append(_plot('Elapsed time versus scale', 'Actual count', 'Elapsed time (s)', []))
    for layer, load_series in load_layers.items():
        charts.append(_plot('Latest result latency versus offered input load — '+str(layer),
                            'Offered rate (Hz)', 'From planned send (ms)', load_series))
    if not load_layers:
        charts.append(_plot('Latest result latency versus offered input load', 'Offered rate (Hz)', 'From planned send (ms)', []))
    charts.append(_plot('Resources over wall-clock time', 'Wall-clock time (s)', 'Resident/cache memory (MiB)', resources))
    counts = Counter(case.get('execution_status', 'incomplete') for case in cases)
    details = []
    for case in cases:
        display = {key: case.get(key) for key in ('id', 'category', 'execution_status', 'requested', 'actual', 'checks',
                                                 'reason', 'partial_progress', 'evidence', 'owned_group_peak_rss_kib')}
        display['artifacts'] = _artifacts(case)
        metrics = {key: value for key, value in case.get('metrics', {}).items()
                   if key not in {'error_samples', 'resource_samples', 'load_samples'}}
        display['metrics'] = metrics
        details.append(f'<details><summary>{_escape(case.get("id", "unnamed"))} — inputs, coverage, checks and evidence</summary>'
                       f'<pre>{_escape(json.dumps(display, ensure_ascii=False, indent=2, default=str))}</pre></details>')
    status = report.get('execution_status', report.get('status', 'not_evaluated'))
    if any(case.get('execution_status') not in SUCCESS for case in cases) and status in SUCCESS:
        status = 'incomplete (one or more cases did not complete)'
    if not cases:
        status = 'incomplete (no cases recorded)'
    metadata = {key: value for key, value in report.items() if key != 'cases'}
    content = '''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Orbital validation evidence</title>
<style>body{font:15px/1.5 system-ui,sans-serif;background:#f4f6f8;color:#192632;margin:0;padding:28px;max-width:1260px;margin:auto}
h1{font-size:29px}h2{margin-top:34px}h3{font-size:17px}.notice{border-left:5px solid #b54708;padding:12px 18px;background:#fff4e8}
table{width:100%;border-collapse:collapse;background:white}td,th{border:1px solid #d6dfe4;padding:8px;text-align:left;overflow-wrap:anywhere}
th{background:#e7edf1}.chart,details{background:white;border:1px solid #d6dfe4;border-radius:8px;padding:18px;margin:16px 0}
svg{width:100%;height:auto}svg text{font:12px system-ui;fill:#384f60}.grid{stroke:#dce5ea;stroke-width:1}
.legend{display:flex;flex-wrap:wrap;gap:7px 20px;font-size:12px}.legend i{display:inline-block;width:12px;height:12px;margin-right:6px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}.empty{color:#85561b}summary{cursor:pointer;font-weight:600}</style></head><body>
<h1>Orbital validation evidence</h1>'''
    content += f'<p>Schema: {_escape(report.get("schema", "unknown"))} · Execution: <strong>{_escape(status)}</strong></p>'
    content += f'<p>Recorded cases: {len(cases)} · {_escape(dict(counts))}</p>'
    certified = report.get('accuracy_certified') is True and bool(cases) and all(
        status == 'passed' for status in accuracy_statuses)
    content += f'<p>Entire profile complete: {_escape(report.get("profile_complete", False))} · All-case accuracy certified: {certified}</p>'
    content += '<p class="notice">Execution completion does not certify accuracy. “measured” has no frozen acceptance budget; “not_evaluated”, “oracle_untrusted”, and “incomplete” are not passes. Curves are recorded samples, not continuous error bounds. Different measurement layers are not additive. Plot lines only connect observations.</p>'
    if warnings:
        content += '<div class="notice"><strong>Evidence warnings</strong><ul>'+''.join(f'<li>{_escape(warning)}</li>' for warning in warnings)+'</ul></div>'
    content += '<h2>Coverage and checks</h2><table><thead><tr><th>Case</th><th>Category</th><th>Execution</th><th>Accuracy</th><th>Correctness</th></tr></thead><tbody>'+''.join(body)+'</tbody></table>'
    content += '<h2>Measured curves</h2>'+''.join(charts)
    content += '<h2>Raw evidence and provenance</h2>'+''.join(details)
    content += '<details><summary>Run configuration and identity</summary><pre>'+_escape(json.dumps(metadata, ensure_ascii=False, indent=2, default=str))+'</pre></details></body></html>\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
