"""H2 ownership, exact output, lazy replay and generation failure contracts."""
import copy
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import numpy as np
import pytest

from cde2.maneuvers.delivery import ChunkReader, SCHEMA
from cde2.maneuvers.preview import trajectory_lists
from cde2.maneuvers.service import ManeuverService
from cde2.maneuvers.trajectory_blocks import SealedPrediction, TrajectoryBlocks
from tests.unit.test_orbital_p2 import frames


def assembled(count=24):
    reader = ChunkReader("job", "generation", retain_blocks=True)
    for frame in frames(count):
        result = reader.accept(frame)
    return reader, result["preview"]


def test_sealed_chunks_are_shared_without_join_and_cannot_be_made_writable(monkeypatch):
    values = frames(24)
    reader = ChunkReader("job", "generation", retain_blocks=True)
    first = reader.accept(values[0])["preview"]["_trajectory"][2]
    original = first.tobytes()
    values[0]["value"]["_trajectory"][2][:] = -1
    assert first.tobytes() == original
    with pytest.raises(ValueError):
        first.flags.writeable = True
    for value in values[1:]:
        result = reader.accept(value)
    blocks = result["preview"]["_trajectory"][2]
    assert isinstance(blocks, TrajectoryBlocks) and not reader.parts
    assert blocks.buffers[0] is first.base.base
    with pytest.raises(FrozenInstanceError):
        blocks.bodies = 2
    view = next(blocks.views())
    view.shape = (view.size,)
    assert next(blocks.views()).shape == (8, 1, 6)
    monkeypatch.setattr(TrajectoryBlocks, "array", lambda *a: pytest.fail("unnecessary full array"))
    assert trajectory_lists(result["preview"])["tracks_m"]["ship"][0] == [0, 1, 2]


@pytest.mark.parametrize("start,stop", [(0, 24), (5, 19), (8, 16), (24, 24), (0, 1)])
def test_cross_block_slices_preserve_float_bits_and_entity_order(start, stop):
    rows = np.arange(24*3*6, dtype=float).reshape(24, 3, 6)
    rows[8, 1, 0] = -0.0
    blocks = TrajectoryBlocks(tuple(rows[i:i+8].tobytes() for i in range(0, 24, 8)), 3)
    ids, required = ("z", "a", "船"), ("船", "z")
    value = {"_trajectory": (ids, required, blocks)}
    expected = trajectory_lists({"_trajectory": (ids, required, rows)}, start=start, stop=stop)
    actual = trajectory_lists(value, start=start, stop=stop)
    assert list(actual["tracks_m"]) == list(ids)
    assert list(actual["velocities_m_s"]) == ["z", "船"]
    for field in ("tracks_m", "velocities_m_s"):
        for body in actual[field]:
            assert np.asarray(actual[field][body]).tobytes() == np.asarray(expected[field][body]).tobytes()


def test_sealing_readonly_view_detaches_its_still_writable_producer():
    source = np.ones((4, 1, 6))
    view = source.view()
    view.flags.writeable = False
    sealed = TrajectoryBlocks.seal(view)
    source[:] = 9
    assert np.all(sealed.array() == 1)
    assert TrajectoryBlocks.seal(sealed) is sealed


@pytest.mark.parametrize("fault", ["dtype", "missing", "duplicate", "generation", "final", "event", "budget"])
def test_invalid_generation_never_publishes_sealed_completion(fault, monkeypatch):
    values = frames(24)
    if fault == "dtype":
        ids, required, states = values[0]["value"]["_trajectory"]
        values[0]["value"]["_trajectory"] = (ids, required, states.astype(np.float32))
    elif fault == "missing":
        del values[1]
    elif fault == "duplicate":
        values.insert(1, values[0])
    elif fault == "generation":
        values[1]["generation"] = "stale"
    elif fault == "final":
        values[-1]["total_points"] += 1
    elif fault == "event":
        values[-1]["value"]["trajectory_events"] = [{"kind": "invalid"}]
    else:
        monkeypatch.setattr("cde2.maneuvers.delivery.MAX_BYTES", 1)
    reader = ChunkReader("job", "generation", retain_blocks=True)
    with pytest.raises(ValueError):
        for value in values:
            assert reader.accept(value)["progress"]


def test_result_cache_is_lazy_and_replays_have_independent_metadata_and_lists(monkeypatch):
    _, value = assembled()
    value.update(nodes=[{"id": "node", "position_m": [1., 2., 3.]}])
    service = ManeuverService(lambda: None, end_time=100)
    command = {"command": "maneuver.preview", "request_id": "cached"}
    packet = {"ok": True, "preview": value, "preview_token": "token"}
    original_lists = TrajectoryBlocks.lists
    monkeypatch.setattr(TrajectoryBlocks, "lists", lambda *a, **k: pytest.fail("eager cache materialization"))
    service._remember(command, packet)
    stored = service.results["cached"][1]["preview"]
    assert isinstance(stored, SealedPrediction)
    assert stored.states is value["_trajectory"][2]
    assert copy.deepcopy(stored) is stored
    value["nodes"][0]["position_m"][0] = 99
    value["times_s"][0] = -99
    monkeypatch.setattr(TrajectoryBlocks, "lists", original_lists)
    replay = service.handle(command, 0)
    assert replay["preview"]["times_s"][0] == 0
    assert replay["preview"]["nodes"][0]["position_m"][0] == 1
    replay["preview"]["tracks_m"]["ship"][0][0] = 999
    replay["preview"]["nodes"].clear()
    query = {"command": "maneuver.result", "request_id": "query", "target_request_id": "cached",
             "stream_instance_id": service.instance_id}
    queried = service.handle(query, 0)
    assert queried["result"]["preview"]["tracks_m"]["ship"][0][0] == 0
    assert queried["result"]["preview"]["nodes"] and queried["result"]["preview_token"] == "token"
    assert service.handle({**command, "samples": 123}, 0)["code"] == "request_conflict"
    service.close()
    assert not service.results and not service.result_sizes and service.result_bytes == 0


def test_cache_byte_budget_evicts_without_invalidating_external_block_owners():
    # Four roughly 10 MiB sealed values exceed 32 MiB even though their bytes
    # happen to be shared in this test. Charging each cache entry is conservative.
    rows = TrajectoryBlocks((bytes(48*220000),), 1)
    value = {"_trajectory": (("ship",), ("ship",), rows)}
    service = ManeuverService(lambda: None, end_time=100)
    for i in range(4):
        service._remember({"request_id": str(i)}, {"preview": value})
    assert "0" not in service.results
    assert service.result_bytes == sum(service.result_sizes.values()) <= 32*1024*1024
    assert rows.array()[0, 0, 0] == 0
    service._remember({"request_id": "oversize"}, {"queued": True})
    service._remember({"request_id": "oversize"}, {"preview": {
        "_trajectory": (("ship",), ("ship",), TrajectoryBlocks((bytes(48*700000),), 1))}})
    assert "oversize" not in service.results
    assert service.result_bytes == sum(service.result_sizes.values())
    service.close()


def test_chunk_service_terminal_keeps_sealed_cache_and_legacy_query_contract(monkeypatch):
    _, value = assembled(24)
    service = ManeuverService(lambda: None, end_time=100)
    command = {"request_id": "p", "command": "maneuver.reference", "progress_protocol": SCHEMA}
    job = SimpleNamespace(request={"snapshot_id": "snapshot"}, wire_count=0, wire_sequence=0,
        poll=lambda: {"ok": True, "progress": False, "reference": value})
    service.pending = (job, command, 0)
    monkeypatch.setattr(TrajectoryBlocks, "array", lambda *a: pytest.fail("unnecessary full array"))
    packets = service.poll()
    assert packets[-1]["trajectory"]["kind"] == "final"
    assert "tracks_m" not in packets[-1]["reference"]
    assert isinstance(service.results["p"][1]["reference"], SealedPrediction)
    replay = service.handle(command, 0)
    assert "trajectory" not in replay and len(replay["reference"]["tracks_m"]["ship"]) == 24
    service.close()
