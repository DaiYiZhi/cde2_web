"""The load generator must not conceal overload or accept stale/partial results."""
import importlib.util
import math
from pathlib import Path
import shutil
import subprocess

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
