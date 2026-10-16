"""The load generator must not conceal overload or accept stale/partial results."""
import importlib.util
import math
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location("orbital_validation_load", Path(__file__).resolve().parents[2] / "tools/benchmarks/orbital_validation_load.py")
load = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(load)


def test_fixed_arrivals_preserve_delays_instead_of_closed_loop_rescheduling():
    schedule = load.Schedule(100, 10, 1)
    assert list(schedule.due(100)) == [(0, 100)]
    delayed = list(schedule.due(100.45))
    assert delayed == [(1, 100.1), (2, 100.2), (3, 100.3), (4, 100.4)]
    assert 100.45 - delayed[0][1] == pytest.approx(.35)
    assert list(schedule.due(105)) == [(i, 100 + i / 10) for i in range(5, 10)]
    assert list(schedule.due(106)) == []


@pytest.mark.parametrize("rate,duration", [(0, 1), (1, -1), (math.inf, 1), (1, math.nan)])
def test_invalid_schedule_cannot_look_like_an_empty_success(rate, duration):
    with pytest.raises(ValueError):
        load.Schedule(0, rate, duration)


def test_latency_summary_uses_nearest_rank_and_keeps_empty_evidence_explicit():
    assert load._summary([]) == {"count": 0, "min": None, "p50": None, "p95": None, "p99": None, "max": None}
    summary = load._summary([30., 10., 20., 40.])
    assert summary["count"] == 4
    assert summary["p50"] == 20.
    assert summary["p95"] == 40.
    assert summary["max"] == 40.


def test_revision_statistics_use_full_log_and_bound_embedded_evidence(tmp_path):
    import json
    path = tmp_path / "revisions.jsonl"
    with path.open("w") as stream:
        for index in range(8205):
            stream.write(json.dumps({"event": "first_valid", "latest": True, "latency_ms": 1.})+"\n")
            stream.write(json.dumps({"event": "complete", "request_id": str(index), "latest": index % 2 == 0,
                                     "revision_age": index % 2, "planned_latency_ms": index+1.})+"\n")
    metrics, embedded = load._revision_statistics(path)
    assert metrics["all_complete"]["count"] == metrics["all_first_valid"]["count"] == 8205
    assert metrics["all_complete"]["p95"] == math.ceil(.95*8205)
    assert metrics["latest_complete_ratio"] == 4103/8205
    assert metrics["latest_first_valid"]["count"] == 8205
    assert len(embedded) == 8192 and embedded[0]["request_id"] == "13"


def test_latest_consumer_rejects_old_body_revision_context_and_request():
    guard = load.LatestResult()
    command = {"request_id": "new", "body_id": "ship_1", "edit_revision": 9}
    guard.expect(command, 3)
    packet = {**command, "context_revision": 3}
    assert guard.accepts(packet)
    for field, bad in (("request_id", "old"), ("body_id", "ship_0"), ("edit_revision", 8), ("context_revision", 2)):
        assert not guard.accepts({**packet, field: bad})
    assert guard.stale == 4


def chunk():
    return {"trajectory": {"kind": "chunk", "sequence": 0, "generation": "g", "start_index": 0},
            "preview": {"times_s": [0., 1.], "tracks_m": {"ship": [[1., 0., 0.], [2., 0., 0.]]},
                        "velocities_m_s": {"ship": [[1., 0., 0.], [1., 0., 0.]]}}}


def final():
    return {"trajectory": {"kind": "final", "sequence": 1, "generation": "g", "total_points": 2},
            "preview": {"complete": True}}


def test_complete_chunk_contract_and_fault_injection():
    check = load.ChunkCheck("ship")
    assert check.accept(chunk()) is False
    assert check.accept(final()) is True
    for fault in ("missing", "nan", "body", "ordering"):
        damaged = chunk()
        if fault == "missing": damaged["trajectory"]["start_index"] = 1
        if fault == "nan": damaged["preview"]["tracks_m"]["ship"][1][0] = math.nan
        if fault == "body": damaged["preview"]["velocities_m_s"] = {}
        if fault == "ordering": damaged["preview"]["times_s"] = [1., 0.]
        with pytest.raises(ValueError):
            load.ChunkCheck("ship").accept(damaged)
    for field, bad in (("generation", "other"), ("total_points", 3), ("sequence", 2)):
        check = load.ChunkCheck("ship")
        check.accept(chunk())
        damaged = final()
        damaged["trajectory"][field] = bad
        with pytest.raises(ValueError):
            check.accept(damaged)


def test_load_profile_contains_closed_loop_and_stable_connection_controls():
    import json
    profile = json.loads((Path(__file__).resolve().parents[2] / "tools/benchmarks/orbital_validation.json").read_text())
    cases = profile["profiles"]["Standard"]["cases"]
    closed = next(case for case in cases if case["id"] == "service-closed-loop")
    stable = next(case for case in cases if case["id"] == "browser-stable")
    assert closed["arrival_mode"] == "closed_loop"
    assert stable["reconnect"] is False


@pytest.mark.parametrize("mode,rate", [("open_loop", 100), ("closed_loop", 100), ("open_loop", 10)])
def test_revision_metrics_measure_stale_completions_and_closed_loop_backpressure(tmp_path, monkeypatch, mode, rate):
    from cde2.maneuvers import service as service_module

    class Clock:
        now = 100.

        def monotonic(self):
            return self.now

        def sleep(self, duration):
            self.now += duration

    clock = Clock()

    class Service:
        instance_id, context_revision = "test", 0
        pending = delivery = waiting_preview = waiting_reference = worker = None
        result_bytes = 0
        results, outbox = {}, []

        def __init__(self, *args, **kwargs):
            self.responses = []

        def handle(self, command, _):
            identity = {key: command[key] for key in ("command", "request_id", "body_id", "edit_revision")}
            identity.update(ok=True, context_revision=0)
            first = chunk()
            first["preview"]["tracks_m"]["ship_0"] = first["preview"]["tracks_m"].pop("ship")
            first["preview"]["velocities_m_s"]["ship_0"] = first["preview"]["velocities_m_s"].pop("ship")
            self.responses.extend([(clock.now+.015, {**identity, **first}),
                                   (clock.now+.02, {**identity, **final()})])
            return {**identity, "queued": True}

        def poll(self):
            ready = [packet for when, packet in self.responses if when <= clock.now]
            self.responses = [(when, packet) for when, packet in self.responses if when > clock.now]
            return ready

        def close(self, **kwargs):
            pass

    flight = SimpleNamespace(native=True, sim=SimpleNamespace(t=0.), executions=[],
                             crafts={"ship_0": SimpleNamespace(fuel_mass_kg=100.)})
    monkeypatch.setattr(load, "time", clock)
    monkeypatch.setattr(load, "_setup", lambda *_: None)
    monkeypatch.setattr(load, "make_scene", lambda *_: (flight, lambda: {}, None, 1.))
    monkeypatch.setattr(load, "_process_metrics", lambda _: {"rss_bytes": 0, "fd_count": 0})
    monkeypatch.setattr(service_module, "ManeuverService", Service)
    spec = {"id": "revision-contract", "kind": "service_open_loop", "arrival_mode": mode,
            "duration_s": .1, "rate_hz": rate, "crafts": 1, "horizon_s": 1., "samples": 2}
    result = load._service_case(spec, tmp_path, clock.now+1.)
    assert result["execution_status"] == "completed"
    counts, metrics = result["metrics"]["counts"], result["metrics"]["revision_latency"]
    assert counts["offered"] == counts["completed"] >= 1
    assert result["actual"]["wall_duration_s"] >= spec["duration_s"]
    assert metrics["all_complete"]["count"] == counts["completed"]
    assert metrics["settle_time_ms"] is not None and metrics["settle_time_ms"] >= 0
    if mode == "closed_loop":
        assert counts["offered"] < 10
        assert metrics["latest_complete_ratio"] == 1.
        assert metrics["revision_age"]["max"] == 0
    elif rate == 100:
        assert counts["offered"] == 10
        assert counts["completed_stale"] > 0
        assert metrics["latest_complete_ratio"] < 1.
        assert metrics["revision_age"]["max"] > 0
    else:
        assert counts["offered"] == 1
        assert metrics["latest_complete_ratio"] == 1.
        assert metrics["settle_time_ms"] == 0.


def test_missing_final_or_coverage_cannot_be_complete():
    check = load.ChunkCheck("ship")
    assert check.accept(chunk()) is False
    damaged = final()
    damaged["preview"]["complete"] = False
    with pytest.raises(ValueError, match="horizon"):
        check.accept(damaged)
    check = load.ChunkCheck("ship", expected_end=2.)
    check.accept(chunk())
    with pytest.raises(ValueError, match="endpoint"):
        check.accept(final())


def test_browser_probe_distinguishes_current_partial_geometry_from_confirmable_completion():
    """Execute the same JS classifier installed in production-browser probes."""
    node = shutil.which("node")
    assert node, "Managed Node is required; browser contract coverage must not silently skip"
    module = (Path(__file__).resolve().parents[2] / "tools/benchmarks/orbital_validation_browser_contract.mjs").as_uri()
    script = """
import { presentationState, validateCoverage } from MODULE;
import assert from 'node:assert/strict';
const latest = {revision: 9};
const partial = {displayPreview:{edit_revision:9,complete:false},predictionFeedback:{desiredRevision:9},previewStale:true,canConfirm:false};
assert.deepEqual(presentationState(partial, latest, true), {revision:9,current:true,full:false,regressed:false});
const complete = {...partial,displayPreview:{edit_revision:9,complete:true},previewStale:false,canConfirm:true};
assert.equal(presentationState(complete,latest,true).full,true);
// Inject an old response, a newly edited request, missing geometry and an old token.
assert.equal(presentationState({...partial,displayPreview:{edit_revision:8,complete:true}},latest,true).current,false);
assert.equal(presentationState({...partial,predictionFeedback:{desiredRevision:10}},latest,true).current,false);
assert.equal(presentationState(complete,latest,false).current,false);
assert.equal(presentationState({...complete,canConfirm:false},latest,true).full,false);
assert.equal(presentationState({...complete,previewStale:true},latest,true).full,false);
assert.equal(presentationState(complete,latest,true,10).regressed,true);
// A nonzero live epoch must cover initial_t + horizon, not horizon alone.
const block = {times_s:[100,160,220],tracks_m:{ship:[[1,0,0],[2,0,0],[3,0,0]],earth:[[0,0,0],[0,0,0],[0,0,0]]},velocities_m_s:{ship:[[1,0,0],[1,0,0],[1,0,0]],earth:[[0,0,0],[0,0,0],[0,0,0]]}};
const snapshot = {...complete,plan:{body_id:'ship'},samples:3,horizon:120,displayPreview:{...complete.displayPreview,
  time_s:100,coverage_start_s:100,coverage_end_s:220,requested_end_s:220,trajectory_chunks:[block]}};
const wire = {purpose:'confirm',body_id:'ship',reference_body_id:'earth',edit_revision:9,samples:3,horizon_s:120};
const spec = {samples:3,horizon_s:120}, ids = ['ship','earth'];
assert.deepEqual(validateCoverage(snapshot,wire,spec,ids).errors,[]);
assert.equal(validateCoverage(snapshot,wire,spec,ids).actual.horizon_s,120);
assert.ok(validateCoverage(snapshot,wire,{...spec,samples:4},ids).errors.length);
assert.ok(validateCoverage(snapshot,wire,{...spec,horizon_s:121},ids).errors.length);
assert.ok(validateCoverage(snapshot,{...wire,edit_revision:8},spec,ids).errors.length);
assert.ok(validateCoverage(snapshot,wire,spec,[...ids,'missing']).errors.length);
assert.ok(validateCoverage({...snapshot,displayPreview:{...snapshot.displayPreview,coverage_end_s:220.000001}},wire,spec,ids).errors.length);
""".replace("MODULE", repr(module))
    subprocess.run([node, "--input-type=module", "-e", script], check=True, capture_output=True, text=True, timeout=10)
