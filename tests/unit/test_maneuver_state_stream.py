from types import SimpleNamespace

import pytest

from cde2.maneuvers.model import parse_plan
from cde2.maneuvers.service import ManeuverService
from cde2.maneuvers.state_stream import ManeuverStateCache, ManeuverStateStream, STATE_PROTOCOL
from tests.unit.test_native_maneuvers import definition, flight


def test_sparse_stream_matches_full_authority_through_burn_revision_abort_and_completion():
    runtime = flight()
    for i in range(1, 5):
        runtime.sim.add(m=0, x=10+i)
        runtime.register(f"coast_{i}", i)
    service = ManeuverService(lambda: runtime, end_time=100)
    sent = []
    stream = ManeuverStateStream(service, SimpleNamespace(display=True, write=sent.append))
    subscribe = {"command": "maneuver.status", "state_protocol": STATE_PROTOCOL}
    stream.write_result(subscribe, {"ok": True}, from_peer=False)
    assert not stream.subscribed
    stream.write_result(subscribe, {"ok": True}, from_peer=True)
    view = ManeuverStateCache(sent.pop())
    sent.clear()
    stream.publish()
    assert not sent

    def check():
        stream.publish()
        sent.extend(service.poll())
        output = sent.copy()
        sent.clear()
        for packet in output:
            if packet["type"] == "maneuver_state_delta":
                assert all(row["body_id"] in ("ship", "coast_1") for row in packet["crafts"])
                view.apply(packet)
        full = view.snapshot()
        full.pop("state_revision")
        reference = service.state_packet()
        latest_sample = full.pop("time_s")
        authority_time = reference.pop("time_s")
        if any(packet["type"] == "maneuver_state_delta" for packet in output):
            assert latest_sample == authority_time
        else:
            assert latest_sample <= authority_time
        assert full == reference
        return output

    runtime.schedule(parse_plan(definition(duration=12)), 1)
    runtime.schedule(parse_plan({**definition(duration=4), "body_id": "coast_1"}), 2)
    check()
    runtime.advance(3)
    check()
    assert runtime.crafts["ship"].fuel_mass_kg < 100 and runtime.crafts["coast_1"].fuel_mass_kg < 100
    runtime.schedule(parse_plan(definition(duration=12, revision=2)), 5, replace=True)
    check()
    assert view.rows["ship"]["pending_revision"] == 2
    runtime.advance(5)
    check()
    assert view.rows["ship"]["plan"]["revision"] == 2
    runtime.advance(7)
    completed = check()
    assert view.rows["coast_1"]["status"] == "completed"
    event = next(p for p in completed if p["type"] == "maneuver_event" and p["body_id"] == "coast_1")
    assert completed[-1]["event_sequence"] == event["event_sequence"]
    runtime.abort("ship")
    check()
    assert view.rows["ship"]["status"] == "aborted"
    fuel = view.rows["ship"]["fuel_mass_kg"]
    runtime.advance(20)
    check()
    assert view.rows["ship"]["fuel_mass_kg"] == fuel
    stream.write_result(subscribe, {"ok": True}, from_peer=True)
    result, fresh = sent
    assert result == {"ok": True}
    assert fresh == {**service.state_packet(), "state_revision": view.header["state_revision"] + 1}
    sent.clear()
    assert stream.reconnect_state() == service.state_packet()
    stream.publish()
    assert sent == [service.state_packet()]


def test_delta_cache_rejects_gaps_unknown_bodies_and_other_instances_atomically():
    base = {"type": "maneuver_state", "stream_instance_id": "a", "state_revision": 3,
            "context_revision": 1, "event_sequence": 2, "time_s": 1, "crafts": [{"body_id": "a"}]}
    state = ManeuverStateCache(base)
    delta = {**base, "type": "maneuver_state_delta", "schema": STATE_PROTOCOL, "base_state_revision": 3,
             "state_revision": 4, "crafts": [{"body_id": "a", "fuel_mass_kg": 9}]}
    for change in ({"base_state_revision": 2}, {"stream_instance_id": "b"}, {"context_revision": 0},
                   {"event_sequence": 1}, {"crafts": [{"body_id": "a"}, {"body_id": "b"}]}):
        with pytest.raises(ValueError):
            state.apply({**delta, **change})
        assert state.snapshot() == base
    state.apply(delta)
    assert state.snapshot()["crafts"] == delta["crafts"]
    assert state.snapshot()["time_s"] == delta["time_s"]
